"""The `video` tool against a fake router on httpx's MockTransport, writing through a REAL FilesTool
(so confinement is the files tool's own), on a fake clock (so a 20-minute deadline takes no time).

What it must guarantee: one valid MP4 lands in the project or nothing does; the router's job is
deleted whatever happened; Stop frees the Sparks within seconds, also while the create hangs; the
gate is free after every exit; the model never sees media."""
import asyncio
import base64
import io
import json
import os
import re
import stat

import httpx
import pytest
from PIL import Image
from pydantic import BaseModel, ValidationError

from glyph import config
from glyph.agent import progress
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import run_agent
from glyph.builtin.tools import FilesTool
from glyph.model_servers import ModelServer
from glyph.media import discovery, gate
from glyph.plugins.video.tool import SIZES, VideoArgs, VideoTool
from glyph.tools.base import Tool, ToolRegistry

MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 40 + b"payload"
CHIP = ModelServer(id="chip", name="chip", base_url="http://chip.test/v1")


@pytest.fixture(autouse=True)
def _clean():
    discovery.reset()
    gate._reset_for_tests()
    gate.set_exclusive_check(discovery.exclusive_for)
    yield
    gate.set_exclusive_check(None)
    gate._reset_for_tests()
    discovery.reset()


class Router:
    """Scriptable: polls until done, the final status, a 503 on create, a 404 mid-poll, a hanging
    create, a cancel that takes `cancel_polls` gets to land."""

    def __init__(self, polls=2, final="completed", content=MP4, create=None, lost_after=None,
                 hang_create=False, cancel_polls=1, models=None, poll_error=None,
                 no_progress=False):
        self.polls, self.final, self.content = polls, final, content
        self.create, self.lost_after, self.hang_create = create, lost_after, hang_create
        self.cancel_polls, self.poll_error = cancel_polls, poll_error
        self.no_progress = no_progress
        self.models = models or {"data": [{"id": "qwen", "kind": "llm"},
                                          {"id": "MiniMax-H3", "kind": "video"}],
                                 "concurrent_kinds": False}
        self.requests: list[tuple[str, str]] = []
        self.created_body: dict | None = None
        self.gets = 0
        self.cancelled_at: int | None = None
        self.size = "768x448"
        self.i2v = False
        self.refs = None                    # the labels the router gave the references, if any

    def job(self, status, **kw):
        j = {"id": "j1", "object": "video", "model": "MiniMax-H3", "status": status,
             "progress": kw.pop("progress", 0), "seconds": "5.0", "size": self.size,
             "seed": 42, **kw}
        if self.i2v:
            j["image_to_video"] = True
        if self.refs is not None:
            j["references"] = self.refs
        if self.no_progress:
            del j["progress"]
        return j

    async def __call__(self, req: httpx.Request):
        path, method = req.url.path, req.method
        self.requests.append((method, path))
        if path == "/v1/models":
            return httpx.Response(200, json=self.models)
        if path == "/v1/videos" and method == "POST":
            self.created_body = json.loads(req.content)
            refused = self.read_images(self.created_body)
            if refused is not None:
                return refused
            if self.hang_create:
                # True = forever; an Event = until the test lets the router answer.
                await (asyncio.Event() if self.hang_create is True else self.hang_create).wait()
            if self.create is not None:
                return self.create
            return httpx.Response(200, json=self.job("queued"))
        if path == "/v1/videos/j1/cancel":
            self.cancelled_at = self.gets
            return httpx.Response(200, json=self.job("in_progress"))
        if path == "/v1/videos/j1" and method == "DELETE":
            return httpx.Response(200, json={"id": "j1", "deleted": True})
        if path == "/v1/videos/j1" and method == "GET":
            self.gets += 1
            if self.poll_error is not None:
                err = self.poll_error(self.gets)
                if err is not None:
                    raise err
            if self.lost_after is not None and self.gets > self.lost_after:
                return httpx.Response(404, json={"error": {"message": "no such video"}})
            if self.cancelled_at is not None:
                if self.gets - self.cancelled_at >= self.cancel_polls:
                    return httpx.Response(200, json=self.job("cancelled"))
                return httpx.Response(200, json=self.job("in_progress"))
            if self.gets <= self.polls:
                return httpx.Response(200, json=self.job("in_progress", progress=30 * self.gets))
            if self.final == "failed":
                return httpx.Response(200, json=self.job("failed", error={"message": "the GPU fell over"}))
            return httpx.Response(200, json=self.job(self.final, progress=100, generation_s=55.5))
        if path == "/v1/videos/j1/content":
            return httpx.Response(200, content=self.content, headers={"content-type": "video/mp4"})
        return httpx.Response(404)

    def read_images(self, body):
        """The router's image-to-video contract (2026-10-09): a data URL or plain base64 (or
        {"image_url": ...}); png/jpeg/webp up to 20 MB; a remote URL or anything else is a 400.
        Without `size`, the video takes the first image's own aspect at about 768x448."""
        first = body.get("input_reference", body.get("first_frame"))
        last = body.get("last_frame")
        if first is None and last is None:
            return None
        sizes = []
        for v in (first, last):
            if v is None:
                continue
            if isinstance(v, dict):
                v = v.get("image_url", "")
            if not isinstance(v, str) or v.startswith(("http://", "https://")):
                return _bad("image must be a data URL or base64, not a remote URL")
            raw = v.split(",", 1)[1] if v.startswith("data:") else v
            try:
                data = base64.b64decode(raw, validate=True)
                img = Image.open(io.BytesIO(data))
                img.load()
            except Exception:                              # noqa: BLE001
                return _bad("image is unreadable")
            if img.format not in ("PNG", "JPEG", "WEBP") or len(data) > 20 * 1000 * 1000:
                return _bad("image must be png/jpeg/webp up to 20 MB")
            sizes.append(img.size)
        if body.get("image_fit", "crop") not in ("crop", "pad", "stretch"):
            return _bad("image_fit must be crop, pad or stretch")
        self.i2v = True
        if "size" in body:
            self.size = body["size"]
        else:
            w, h = sizes[0]
            self.size = "768x448" if w >= h else "448x768"
        return None

    def did(self, method, path):
        return (method, path) in self.requests


def _bad(message):
    return httpx.Response(400, json={"error": {"type": "invalid_request_error", "message": message}})


def png(w=64, h=40, fmt="PNG") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (200, 80, 20)).save(buf, format=fmt)
    return buf.getvalue()


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    async def sleep(self, s):
        self.t += s
        await asyncio.sleep(0)


@pytest.fixture
def project(tmp_path):
    p = tmp_path / "proj"
    p.mkdir()
    return p


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def router():
    return Router()


def make(project, router, clock, settings=None, servers=None):
    files = FilesTool()
    files.base_dir = str(project)
    s = {"video_gen_enabled": True, **(settings or {})}
    return VideoTool(settings=lambda: s, servers=lambda: servers if servers is not None else [CHIP],
                     files=files, transport=httpx.MockTransport(router),
                     now=clock.now, sleep=clock.sleep)


@pytest.fixture
def tool(project, router, clock):
    return make(project, router, clock)


def args(path="media/clip.mp4", **kw):
    return VideoArgs(prompt="a lighthouse at night", path=path, **kw)


def stop_when(pred):
    """Bind a stop flag the way the engine does for a run (gate.run_stopped)."""
    return gate.run_stopped.set(pred)


def gate_is_free():
    return gate.rendering("chip") is None and gate.waiting("chip") is None


def leftovers(project):
    return [p.name for p in project.rglob("*") if p.name.endswith((".tmp", ".part"))]


# ── the happy path ──────────────────────────────────────────────────────────────────────────────

async def test_the_happy_path_writes_a_valid_mp4_atomically(tool, router, project):
    out = await tool.run(args())
    assert out["ok"] is True, out
    target = project / "media" / "clip.mp4"
    assert target.read_bytes() == MP4
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert leftovers(project) == []
    assert router.did("DELETE", "/v1/videos/j1")
    assert router.created_body == {"model": "MiniMax-H3", "prompt": "a lighthouse at night",
                                   "seconds": 5.0, "size": "768x448"}
    assert (out["path"], out["seconds"], out["size"], out["seed"], out["render_s"]) == (
        "media/clip.mp4", 5.0, "768x448", 42, 55.5)
    assert gate_is_free()


async def test_an_existing_file_keeps_its_mode(tool, project):
    target = project / "clip.mp4"
    target.write_bytes(b"old")
    os.chmod(target, 0o600)
    out = await tool.run(args("clip.mp4"))
    assert out["ok"] is True, out
    assert target.read_bytes() == MP4 and stat.S_IMODE(target.stat().st_mode) == 0o600


async def test_a_path_outside_the_project_is_refused(tool, router, tmp_path):
    asked = []

    async def deny(path, action):
        asked.append(path)
        return False
    tool.files.approver = deny
    out = await tool.run(args(str(tmp_path / "elsewhere" / "clip.mp4")))
    assert out["ok"] is False and "outside" in out["error"].lower() and asked
    assert not (tmp_path / "elsewhere").exists()
    assert not router.did("POST", "/v1/videos")


async def test_a_path_that_is_not_mp4_is_refused(tool, router):
    out = await tool.run(args("clip.mov"))
    assert out["ok"] is False and ".mp4" in out["error"]
    assert not router.did("POST", "/v1/videos")


async def test_a_non_mp4_download_is_refused_and_nothing_is_left(project, clock):
    r = Router(content=b"<html>not a video</html>")
    out = await make(project, r, clock).run(args())
    assert out["ok"] is False and "mp4" in out["error"].lower()
    assert not (project / "media" / "clip.mp4").exists()
    assert leftovers(project) == []
    assert r.did("DELETE", "/v1/videos/j1") and gate_is_free()


async def test_an_empty_download_is_refused(project, clock):
    r = Router(content=b"")
    out = await make(project, r, clock).run(args())
    assert out["ok"] is False and not (project / "media" / "clip.mp4").exists()
    assert leftovers(project) == []


# ── the error table ─────────────────────────────────────────────────────────────────────────────

async def test_failed_status_returns_the_routers_message(project, clock):
    r = Router(final="failed")
    out = await make(project, r, clock).run(args())
    assert out == {"ok": False, "error": "the GPU fell over"}
    assert r.did("DELETE", "/v1/videos/j1") and gate_is_free()


async def test_a_forgotten_job_fails_cleanly(project, clock):
    r = Router(polls=5, lost_after=1)
    out = await make(project, r, clock).run(args())
    assert out["ok"] is False and "restarted and lost the job" in out["error"]
    assert gate_is_free() and leftovers(project) == []


async def test_503_is_named_with_the_server(project, clock):
    r = Router(create=httpx.Response(503, json={"error": {"message": "could not free memory"}}))
    out = await make(project, r, clock).run(args())
    assert out == {"ok": False, "error": "the video model could not start on chip (memory)"}
    assert gate_is_free()


async def test_400_returns_the_routers_message(project, clock):
    r = Router(create=httpx.Response(400, json={"error": {"message": "seconds must be <= 15"}}))
    out = await make(project, r, clock).run(args())
    assert out == {"ok": False, "error": "seconds must be <= 15"}


async def test_a_flaky_poll_is_retried_with_backoff_then_gives_up(project, clock):
    r = Router(polls=3, poll_error=lambda n: httpx.ConnectError("down") if n >= 2 else None)
    out = await make(project, r, clock).run(args())
    assert out["ok"] is False and "chip" in out["error"]
    assert r.gets == 2 + 3                    # the failing poll and its three retries
    assert r.did("DELETE", "/v1/videos/j1") and gate_is_free()


async def test_one_flaky_poll_is_survived(project, clock):
    r = Router(polls=3, poll_error=lambda n: httpx.ConnectError("blip") if n == 2 else None)
    out = await make(project, r, clock).run(args())
    assert out["ok"] is True, out


async def test_cancelled_by_someone_else(project, clock):
    r = Router(final="cancelled")
    out = await make(project, r, clock).run(args())
    assert out == {"ok": False, "error": "the video was cancelled on the server"}
    assert gate_is_free()


async def test_the_job_deadline_cancels_after_20_minutes(project, clock):
    r = Router(polls=10_000)
    out = await make(project, r, clock).run(args())
    assert out == {"ok": False, "error": "the video did not finish within 20 minutes"}
    assert r.did("POST", "/v1/videos/j1/cancel") and r.did("DELETE", "/v1/videos/j1")
    assert 20 * 60 <= clock.t <= 20 * 60 + 10
    assert gate_is_free()


async def test_not_enabled_or_no_video_model_is_named(project, clock):
    r = Router()
    off = await make(project, r, clock, settings={"video_gen_enabled": False}).run(args())
    assert off["ok"] is False and "not turned on" in off["error"]
    r = Router(models={"data": [{"id": "qwen", "kind": "llm"}]})
    none = await make(project, r, clock).run(args())
    assert none == {"ok": False, "error": "none of your model servers (chip) offers a video model"}
    assert not r.did("POST", "/v1/videos")
    assert "llm-server.local" not in none["error"]


async def test_unreachable_servers_are_named_not_called_videoless(project, clock):
    def down(req):
        raise httpx.ConnectError("refused")
    files = FilesTool()
    files.base_dir = str(project)
    other = ModelServer(id="mac", name="mac", base_url="http://mac.test/v1")
    t = VideoTool(settings=lambda: {"video_gen_enabled": True}, servers=lambda: [CHIP, other],
                  files=files, transport=httpx.MockTransport(down), now=clock.now, sleep=clock.sleep)
    out = await t.run(args())
    assert out == {"ok": False,
                   "error": "could not reach your model servers (chip, mac) to look for a video model"}
    discovery.reset()

    def half(req):
        if req.url.host == "mac.test":
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json={"data": [{"id": "qwen", "kind": "llm"}]})
    t._transport = httpx.MockTransport(half)
    out = await t.run(args())
    assert out == {"ok": False, "error": (
        "none of your model servers that answered offers a video model; mac did not answer")}


async def test_no_files_tool_is_refused(router, clock):
    t = VideoTool(settings=lambda: {"video_gen_enabled": True}, servers=lambda: [CHIP],
                  transport=httpx.MockTransport(router), now=clock.now, sleep=clock.sleep)
    out = await t.run(args())
    assert out["ok"] is False and not router.did("POST", "/v1/videos")


# ── Stop ────────────────────────────────────────────────────────────────────────────────────────

async def test_stop_between_polls_cancels_waits_deletes_and_returns(project, clock):
    r = Router(polls=10_000, cancel_polls=2)
    token = stop_when(lambda: clock.t >= 10)
    try:
        out = await make(project, r, clock).run(args())
    finally:
        gate.run_stopped.reset(token)
    assert out == {"ok": False, "error": "stopped"}
    assert r.did("POST", "/v1/videos/j1/cancel") and r.did("DELETE", "/v1/videos/j1")
    # It waited for `cancelled` before letting go: the delete came after the job read cancelled.
    i_cancel = r.requests.index(("POST", "/v1/videos/j1/cancel"))
    i_delete = r.requests.index(("DELETE", "/v1/videos/j1"))
    assert r.requests[i_cancel:i_delete].count(("GET", "/v1/videos/j1")) == 2
    assert clock.t <= 10 + 3 + 5
    assert gate_is_free() and leftovers(project) == []


async def test_stop_while_the_cancel_never_lands_is_still_bounded_at_5_s(project, clock):
    r = Router(polls=10_000, cancel_polls=10_000)
    token = stop_when(lambda: clock.t >= 4)
    try:
        out = await make(project, r, clock).run(args())
    finally:
        gate.run_stopped.reset(token)
    assert out == {"ok": False, "error": "stopped"}
    assert clock.t <= 4 + 3 + 5 + 1 and gate_is_free()


async def test_stop_during_create_returns_promptly(project, clock):
    """A create that never answers: Stop returns at once; the gate stays with the create (it may
    yet start a render) until shutdown drains the cleanup, which still lets the gate go."""
    from glyph.plugins.video import tool as video_tool
    r = Router(hang_create=True)
    token = stop_when(lambda: clock.t >= 2)
    try:
        out = await asyncio.wait_for(make(project, r, clock).run(args()), timeout=5)
    finally:
        gate.run_stopped.reset(token)
    assert out == {"ok": False, "error": "stopped"}
    assert clock.t <= 2 + 5
    assert gate.rendering("chip") is not None and video_tool._cleanups
    await video_tool.drain(timeout=0.05)
    assert gate_is_free() and not video_tool._cleanups


async def test_a_create_that_answers_after_stop_is_cancelled_before_chat_gets_the_server(project, clock):
    from glyph.plugins.video import tool as video_tool
    answer = asyncio.Event()
    r = Router(hang_create=answer, polls=10_000)
    token = stop_when(lambda: clock.t >= 2)
    try:
        out = await asyncio.wait_for(make(project, r, clock).run(args()), timeout=5)
    finally:
        gate.run_stopped.reset(token)
    assert out == {"ok": False, "error": "stopped"}
    assert not r.did("POST", "/v1/videos/j1/cancel")      # nothing known to cancel yet

    async def chat():
        async with gate.chat("chip"):
            return r.did("DELETE", "/v1/videos/j1")
    waiter = asyncio.ensure_future(chat())
    for _ in range(20):
        await asyncio.sleep(0)
    assert not waiter.done(), "a chat call got the server while the render may still be starting"
    answer.set()                                          # the router accepted the POST after all
    deleted_first = await asyncio.wait_for(waiter, timeout=5)
    assert r.did("POST", "/v1/videos/j1/cancel") and deleted_first
    await video_tool.drain()
    assert gate_is_free() and not video_tool._cleanups


async def test_a_cancel_aimed_at_the_call_is_not_swallowed_while_a_task_winds_down(tool, clock):
    """`_until` cancels its own task and waits for it; a cancel of the CALLER arriving meanwhile
    (Stop's branch cancel, the tool clock) must still end the caller."""
    started, winding = asyncio.Event(), asyncio.Event()

    async def stubborn():
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            winding.set()
            await asyncio.sleep(0.05)
            raise
    token = stop_when(started.is_set)
    try:
        outer = asyncio.ensure_future(tool._until(stubborn()))
        await asyncio.wait_for(winding.wait(), 2)  # stopped: _until now waits for stubborn's end
        outer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await outer
    finally:
        gate.run_stopped.reset(token)


async def test_stop_while_waiting_at_the_gate_returns(project, clock):
    r = Router()
    token = stop_when(lambda: clock.t >= 6)
    try:
        await discovery.find("video", [CHIP], transport=httpx.MockTransport(r))   # chip is exclusive
        async with gate.chat("chip"):            # a chat call holds the server the whole time
            out = await asyncio.wait_for(make(project, r, clock).run(args()), timeout=5)
    finally:
        gate.run_stopped.reset(token)
    assert out == {"ok": False, "error": "stopped"}
    assert not r.did("POST", "/v1/videos") and gate_is_free()


async def test_a_cancelled_call_still_frees_the_sparks(project, clock):
    """The loop cancels a branch on Stop, and the tool clock cancels a call that runs too long:
    the task is cancelled under the tool, which must still cancel and delete the router's job."""
    r = Router(polls=10_000)
    task = asyncio.ensure_future(make(project, r, clock).run(args()))
    while r.gets < 2:
        await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert r.did("POST", "/v1/videos/j1/cancel") and r.did("DELETE", "/v1/videos/j1")
    assert gate_is_free()


# ── what the model and the person see ───────────────────────────────────────────────────────────

async def test_the_model_sees_no_media(tool, project, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path / "home"))
    s_tok = gate.run_session.set("s1")
    c_tok = progress.call_id.set("c1")
    try:
        out = await tool.run(args())
    finally:
        gate.run_session.reset(s_tok)
        progress.call_id.reset(c_tok)
    assert set(out) <= {"ok", "path", "seconds", "size", "seed", "render_s", "has_video", "_video_copy"}
    assert not any(isinstance(v, (bytes, bytearray)) for v in out.values())
    assert "ftyp" not in json.dumps(out)
    copy = tmp_path / "home" / "videos" / "s1" / "c1.mp4"
    assert out["has_video"] is True and out["_video_copy"] == str(copy)
    assert copy.read_bytes() == MP4


@pytest.mark.parametrize("session,call", [("..", "c1"), ("s1", ".."), ("s/1", "c1"), ("s1", "a.b"),
                                          ("s1", "")])
async def test_an_unsafe_session_or_call_id_gets_no_copy(tool, monkeypatch, tmp_path, session, call):
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path / "home"))
    s_tok, c_tok = gate.run_session.set(session), progress.call_id.set(call)
    try:
        out = await tool.run(args())
    finally:
        gate.run_session.reset(s_tok)
        progress.call_id.reset(c_tok)
    assert out["ok"] is True and "has_video" not in out
    assert not list((tmp_path / "home").rglob("*.mp4"))


async def test_no_session_means_no_copy_and_no_player(tool, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path / "home"))
    out = await tool.run(args())
    assert out["ok"] is True and "has_video" not in out and "_video_copy" not in out
    assert not (tmp_path / "home" / "videos").exists()


async def test_progress_reports_waiting_starting_rendering(project, clock):
    r = Router(polls=2)
    seen: list[str] = []
    token = progress.current.set(seen.append)
    try:
        await discovery.find("video", [CHIP], transport=httpx.MockTransport(r))

        async def hold():
            async with gate.chat("chip"):
                while not any(s.startswith("waiting") for s in seen):
                    await asyncio.sleep(0)
        holder = asyncio.ensure_future(hold())
        await asyncio.sleep(0)
        out = await make(project, r, clock).run(args())
        await holder
    finally:
        progress.current.reset(token)
    assert out["ok"] is True, out
    assert seen[0] == "waiting for the chat calls on chip to finish…"
    assert "starting the video model on chip…" in seen
    rendering = [s for s in seen if s.startswith("rendering")]
    # The router's progress is its sampler's steps now, not a time estimate: said as it is.
    said = [re.fullmatch(r"rendering… (\d+) s \((\d+) %\)", s) for s in rendering]
    assert all(said), rendering
    assert [int(m[2]) for m in said] == [0, 30, 60] and int(said[0][1]) == 0
    assert seen.index("starting the video model on chip…") < seen.index(rendering[0])


async def test_without_progress_only_the_elapsed_time_is_reported(project, clock):
    r = Router(polls=2, no_progress=True)
    seen: list[str] = []
    token = progress.current.set(seen.append)
    try:
        out = await make(project, r, clock).run(args())
    finally:
        progress.current.reset(token)
    assert out["ok"] is True, out
    rendering = [s for s in seen if s.startswith("rendering")]
    assert len(rendering) == 3 and all(re.fullmatch(r"rendering… \d+ s", s) for s in rendering), rendering


async def test_a_video_queued_behind_another_video_says_so(project, clock):
    """Two videos on one server: the second waits for the first, not for chat calls."""
    r = Router(polls=1)
    seen: list[str] = []
    token = progress.current.set(seen.append)
    try:
        await discovery.find("video", [CHIP], transport=httpx.MockTransport(r))

        async def other():
            async with gate.video("chip", session_id="other"):
                while not any(s.startswith("waiting") for s in seen):
                    await asyncio.sleep(0)
        holder = asyncio.ensure_future(other())
        await asyncio.sleep(0)
        out = await make(project, r, clock).run(args())
        await holder
    finally:
        progress.current.reset(token)
    assert out["ok"] is True, out
    assert seen[0] == "waiting for another video on chip to finish…"


async def test_the_session_copy_is_made_off_the_event_loop(tool, monkeypatch, tmp_path):
    """A clip is megabytes; a copy on the loop stalls every session's stream while it runs."""
    import threading
    from glyph.plugins.video import tool as video_tool
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path / "home"))
    threads = []
    real = video_tool.shutil.copyfile

    def spy(*a, **kw):
        threads.append(threading.current_thread())
        return real(*a, **kw)
    monkeypatch.setattr(video_tool.shutil, "copyfile", spy)
    s_tok, c_tok = gate.run_session.set("s1"), progress.call_id.set("c1")
    try:
        out = await tool.run(args())
    finally:
        gate.run_session.reset(s_tok)
        progress.call_id.reset(c_tok)
    assert out["has_video"] is True
    assert threads and threading.main_thread() not in threads


async def test_presets_map_to_sizes_and_seconds_are_bounded(project, clock):
    assert SIZES == {"fast": "768x448", "wide": "864x480", "tall": "448x768", "full": "1344x768"}
    for preset, size in SIZES.items():
        r = Router(polls=0)
        out = await make(project, r, clock).run(args(size=preset, seconds=2, seed=7))
        assert out["ok"] is True
        assert (r.created_body["size"], r.created_body["seconds"], r.created_body["seed"]) == (size, 2.0, 7)
    for bad in (0.5, 15.5):
        with pytest.raises(ValidationError):
            args(seconds=bad)
    with pytest.raises(ValidationError):
        args(size="huge")
    assert "6 minutes" in json.dumps(VideoArgs.model_json_schema())


def test_the_tools_own_bound_fits_a_full_clip():
    assert VideoTool.name == "video" and VideoTool.timeout_s == 1500


# ── the loop: the session copy reaches the row, never the model ─────────────────────────────────

class _VArgs(BaseModel):
    path: str = ""


class _StandIn(Tool):
    name = "video"
    description = "stands in for the video tool"
    args_model = _VArgs

    async def run(self, a):
        return {"ok": True, "path": "a.mp4", "seconds": 5.0, "size": "768x448", "seed": 1,
                "render_s": 50.0, "has_video": True, "_video_copy": "/somewhere/c1.mp4"}


class _Scripted:
    def __init__(self, turns):
        self.turns, self.calls = list(turns), 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        turn = self.turns[min(self.calls, len(self.turns) - 1)]
        self.calls += 1
        return turn


async def test_the_loop_flags_the_row_and_hides_the_copy_from_the_model():
    events: list = []
    llm = _Scripted([AssistantTurn(content="", tool_calls=[ToolCall("c1", "video", '{"path": "a.mp4"}')]),
                     AssistantTurn(content="done", tool_calls=[])])
    messages = await run_agent("make it", llm, ToolRegistry([_StandIn()]), events.append,
                               verify_before_done=False)
    res = next(e for e in events if e.type == "tool_call_result")
    assert res.has_video is True
    assert "has_video" not in res.result and "_video_copy" not in res.result
    fed = json.dumps(messages)
    assert "_video_copy" not in fed and "/somewhere" not in fed and "has_video" not in fed


def test_runs_that_may_not_make_files_cannot_make_a_video():
    from glyph.agent.engine import PLAN_MODE_BLOCKED, REVIEW_BLOCKED, VERIFIER_DISABLED
    assert {"video"} <= VERIFIER_DISABLED and "video" in REVIEW_BLOCKED and "video" in PLAN_MODE_BLOCKED


def test_each_clip_is_its_own_action_for_the_stuck_counter():
    from glyph.agent.loop import coarse_fingerprint
    a = coarse_fingerprint("video", json.dumps({"path": "a.mp4", "prompt": "x"}))
    b = coarse_fingerprint("video", json.dumps({"path": "b.mp4", "prompt": "x"}))
    assert a != b and a == coarse_fingerprint("video", json.dumps({"path": "a.mp4", "prompt": "y"}))


# ── image to video ──────────────────────────────────────────────────────────────────────────────

async def test_a_still_and_a_last_frame_go_as_data_urls_and_the_size_follows_the_image(
        tool, router, project):
    (project / "art").mkdir()
    first, last = png(300, 500), png(300, 500, "JPEG")
    (project / "art" / "hero.png").write_bytes(first)
    (project / "art" / "end.jpg").write_bytes(last)
    out = await tool.run(args(image="art/hero.png", last_image="art/end.jpg", image_fit="pad"))
    assert out["ok"] is True, out
    body = router.created_body
    assert body["input_reference"] == "data:image/png;base64," + base64.b64encode(first).decode()
    assert body["last_frame"] == "data:image/jpeg;base64," + base64.b64encode(last).decode()
    assert body["image_fit"] == "pad"
    assert "size" not in body, "the router follows the still's own aspect when no size is chosen"
    assert out["size"] == "448x768" and out["image_to_video"] is True


async def test_a_size_chosen_with_an_image_is_sent(tool, router, project):
    (project / "hero.webp").write_bytes(png(fmt="WEBP"))
    out = await tool.run(args(image="hero.webp", size="wide"))
    assert out["ok"] is True, out
    assert router.created_body["size"] == "864x480"
    assert router.created_body["input_reference"].startswith("data:image/webp;base64,")
    assert router.created_body["image_fit"] == "crop"


async def test_text_to_video_still_defaults_to_fast_and_sends_no_image(tool, router):
    out = await tool.run(args())
    assert out["ok"] is True, out
    assert router.created_body["size"] == "768x448"
    assert not {"input_reference", "last_frame", "image_fit"} & set(router.created_body)
    assert "image_to_video" not in out


@pytest.mark.parametrize("name,content,why", [
    ("anim.gif", None, "png, jpeg or webp"),
    ("notes.png", b"not an image at all", "png, jpeg or webp"),
])
async def test_an_image_that_is_not_png_jpeg_or_webp_is_refused_before_any_request(
        tool, router, project, name, content, why):
    if content is None:
        buf = io.BytesIO()
        Image.new("RGB", (8, 8)).save(buf, format="GIF")
        content = buf.getvalue()
    (project / name).write_bytes(content)
    out = await tool.run(args(image=name))
    assert out["ok"] is False and why in out["error"] and name in out["error"]
    assert router.requests == []


async def test_an_image_over_20_mb_is_refused_before_any_request(tool, router, project):
    big = project / "huge.png"
    with big.open("wb") as f:
        f.write(png())
        f.truncate(20 * 1000 * 1000 + 1)
    out = await tool.run(args(last_image="huge.png", image="huge.png"))
    assert out["ok"] is False and "20 MB" in out["error"]
    assert router.requests == []


async def test_an_image_outside_the_project_or_missing_is_refused_before_any_request(
        tool, router, tmp_path):
    outside = tmp_path / "secret.png"
    outside.write_bytes(png())
    out = await tool.run(args(image=str(outside)))
    assert out["ok"] is False and "not a file in this project" in out["error"]
    out = await tool.run(args(image="../secret.png"))
    assert out["ok"] is False and "not a file in this project" in out["error"]
    out = await tool.run(args(image="nowhere.png"))
    assert out["ok"] is False and "does not exist" in out["error"]
    assert router.requests == []


async def test_a_last_image_needs_a_first(tool, router, project):
    (project / "end.png").write_bytes(png())
    out = await tool.run(args(last_image="end.png"))
    assert out["ok"] is False and "image" in out["error"]
    assert router.requests == []


async def test_image_fit_is_one_of_three():
    with pytest.raises(ValidationError):
        args(image="a.png", image_fit="zoom")


async def test_an_image_the_person_attached_in_this_conversation_is_accepted(
        tool, router, monkeypatch, tmp_path):
    from glyph.documents import attachments
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path / "home"))
    still = png(500, 300)
    h = attachments.save_attachment("sess1", "still.png", still)
    path = attachments.resolve_attachments("sess1", [h["id"]])["images"][0]["ref"]
    assert path.startswith("attachment:")
    tok = gate.run_session.set("sess1")
    try:
        out = await tool.run(args(image=path))
    finally:
        gate.run_session.reset(tok)
    assert out["ok"] is True, out
    assert router.created_body["input_reference"] == (
        "data:image/png;base64," + base64.b64encode(still).decode())
    assert out["size"] == "768x448"


async def test_another_conversations_attachment_is_refused(tool, router, monkeypatch, tmp_path):
    from glyph.documents import attachments
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path / "home"))
    h = attachments.save_attachment("other", "still.png", png())
    ref = attachments.resolve_attachments("other", [h["id"]])["images"][0]["ref"]
    stored = os.path.join(attachments.attachments_dir("other"), ref.split(":", 1)[1])
    tok = gate.run_session.set("sess1")
    try:
        for bad in (ref,                                         # not attached in THIS conversation
                    f"attachment:../other/{ref.split(':', 1)[1]}",  # traversal
                    "attachment:..", "attachment:",
                    stored):                                     # the absolute file is no way in
            out = await tool.run(args(image=bad))
            assert out["ok"] is False, bad
    finally:
        gate.run_session.reset(tok)
    assert router.requests == []


async def test_an_attachment_reference_outside_a_conversation_is_refused(tool, router):
    out = await tool.run(args(image="attachment:x__still.png"))
    assert out["ok"] is False and "attach" in out["error"]
    assert router.requests == []


async def test_a_file_that_grows_past_20_mb_is_still_refused(tool, router, project, monkeypatch):
    """The size is judged on what is read, not on a stat taken before it."""
    from glyph.plugins.video import tool as video_tool
    monkeypatch.setattr(video_tool, "MAX_IMAGE_BYTES", 100)
    (project / "big.png").write_bytes(png(64, 64))          # well over 100 bytes
    out = await tool.run(args(image="big.png"))
    assert out["ok"] is False and "20 MB" in out["error"]
    assert router.requests == []


@pytest.mark.parametrize("media_tool", ["image", "video"])
async def test_the_first_turn_names_an_attached_image_when_an_attachment_aware_media_tool_is_there(
        media_tool, tmp_path, monkeypatch):
    from glyph.documents import attachments
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path / "home"))
    h = attachments.save_attachment("s1", "still.png", png())
    res = attachments.resolve_attachments("s1", [h["id"]])

    async def first_turn(registry):
        llm = _Scripted([AssistantTurn(content="done", tool_calls=[])])
        msgs = await run_agent("edit it" if media_tool == "image" else "animate it",
                               llm, registry, lambda e: None,
                               verify_before_done=False, attachments=res)
        return next(m for m in msgs if m["role"] == "user")["content"][0]["text"]

    class _Other(_StandIn):
        name = "files_stand_in"

    class _Media(_StandIn):
        name = media_tool

    assert "Attached image" not in await first_turn(ToolRegistry([_Other()]))
    on = await first_turn(ToolRegistry([_Media()]))
    assert f"as attachment:{h['id']}__still.png" in on and str(tmp_path) not in on


async def test_the_fake_router_refuses_what_the_real_one_refuses(router):
    """The fake is only worth what it shares with the contract."""
    assert router.read_images({"input_reference": "https://x/a.png"}).status_code == 400
    assert router.read_images({"input_reference": "data:image/png;base64,AAAA"}).status_code == 400
    ok = base64.b64encode(png()).decode()
    assert router.read_images({"input_reference": {"image_url": "data:image/png;base64," + ok}}) is None
    assert router.read_images({"first_frame": ok, "image_fit": "zoom"}).status_code == 400


# ── references ──────────────────────────────────────────────────────────────────────────────────

async def test_references_go_in_order_with_their_labels_and_sound_and_come_back_labelled(
        tool, router, project):
    (project / "ref").mkdir()
    elf, walk = png(), b"\x00\x00\x00\x18ftypisom" + b"\x01" * 64
    (project / "ref" / "elf.png").write_bytes(elf)
    (project / "ref" / "walk.mp4").write_bytes(walk)
    router.refs = [{"type": "image", "label": "<Picture 1>", "name": "ref/elf.png"},
                   {"type": "video", "label": "<Video 1>", "audio_label": "<Audio 1>",
                    "seconds": 4.0, "name": "ref/walk.mp4"}]
    out = await tool.run(VideoArgs(prompt="<Picture 1> walks like <Video 1>", path="media/clip.mp4", references=[
        {"path": "ref/elf.png", "label": "Picture 1"},
        {"path": "ref/walk.mp4", "label": "Video 1", "sound": True}]))
    assert out["ok"] is True, out
    sent = router.created_body["references"]
    assert sent[0] == {"data": "data:image/png;base64," + base64.b64encode(elf).decode(),
                       "name": "ref/elf.png", "label": "Picture 1"}
    assert sent[1] == {"data": "data:application/octet-stream;base64," + base64.b64encode(walk).decode(),
                       "name": "ref/walk.mp4", "label": "Video 1", "audio": True}
    assert not {"input_reference", "last_frame", "image_fit"} & set(router.created_body)
    assert out["references"] == router.refs


async def test_references_without_labels_or_sound_send_neither(tool, router, project):
    (project / "a.png").write_bytes(png())
    out = await tool.run(args(references=[{"path": "a.png"}]))
    assert out["ok"] is True, out
    assert set(router.created_body["references"][0]) == {"data", "name"}
    assert "references" not in out


async def test_references_and_a_still_are_refused_before_the_router_is_asked(tool, router, project):
    (project / "a.png").write_bytes(png())
    out = await tool.run(args(image="a.png", references=[{"path": "a.png"}]))
    assert out["ok"] is False and "cannot be combined" in out["error"]
    assert router.created_body is None


async def test_a_missing_reference_is_refused_before_the_router_is_asked(tool, router):
    out = await tool.run(args(references=[{"path": "nope.mp4"}]))
    assert out["ok"] is False and "does not exist" in out["error"]
    assert router.created_body is None


def test_at_most_twelve_references():
    with pytest.raises(ValidationError):
        VideoArgs(prompt="x", path="a.mp4", references=[{"path": f"{i}.png"} for i in range(13)])
