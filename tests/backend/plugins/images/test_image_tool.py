"""The image tool, against a fake model server — a router on httpx's MockTransport that lists its
models and answers the OpenAI images API — writing through a REAL FilesTool, so confinement is the
files tool's own, never a copy. Images come from the server since 2026-10-10 (spec
2026-10-10-images-from-the-server-design.md); the local image server is gone."""
import asyncio
import base64
import io
import json
import os

import httpx
import pytest
from PIL import Image

from glyph import config
from glyph.agent import progress
from glyph.builtin.tools import FilesTool
from glyph.media import discovery, gate
from glyph.model_servers import ModelServer
from glyph.plugins.images.tool import ImageArgs, ImageTool, size_for

LISTING = [
    {"id": "GLM-5.3-Flash", "kind": "llm", "concurrent_with_video": False, "concurrent_with_image": False},
    {"id": "Qwen3.8-Flash-Next", "kind": "llm", "concurrent_with_video": True, "concurrent_with_image": True},
    {"id": "MiniMax-H3", "kind": "video"},
    {"id": "Qwen-Image-2.1", "kind": "image"},
]
SERVER = ModelServer("primary", "Primary", "http://router.invalid/v1", "sk-router", 4)


@pytest.fixture(autouse=True)
def _clean_media():
    discovery.reset()
    gate._reset_for_tests()
    gate.set_exclusive_check(discovery.exclusive_for)
    yield
    gate.set_exclusive_check(None)
    discovery.reset()
    gate._reset_for_tests()


def _png(w: int, h: int, mode: str = "RGB") -> bytes:
    buf = io.BytesIO()
    Image.new(mode, (w, h)).save(buf, format="PNG")
    return buf.getvalue()


class Provider:
    """Answers like the router: its model list, and the two image endpoints (after `delay` s)."""

    def __init__(self, image=None, status=200, listing=None, delay=0.0):
        self.image, self.status, self.delay = image, status, delay
        self.listing = LISTING if listing is None else listing
        self.requests: list[httpx.Request] = []

    async def __call__(self, req):
        self.requests.append(req)
        if req.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list", "data": self.listing})
        if req.url.path.startswith("/v1/images/"):
            if self.delay:
                await asyncio.sleep(self.delay)
            if self.status != 200:
                return httpx.Response(self.status, json={"error": {"message": "loading"}})
            if self.image is not None:
                body = self.image
            elif req.url.path.endswith("generations"):
                w, h = map(int, json.loads(req.content)["size"].split("x"))
                body = _png(w, h)
            else:
                body = _png(256, 256)
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(body).decode()}]})
        return httpx.Response(404)

    def images(self):
        return [r for r in self.requests if r.url.path.startswith("/v1/images/")]


def _tool(tmp_path, provider=None, settings=None, asked=None):
    files = FilesTool()
    (tmp_path / "proj").mkdir(exist_ok=True)
    files.base_dir = str(tmp_path / "proj")
    if asked is not None:
        async def approver(path, action):
            asked.append(path)
            return False
        files.approver = approver
    provider = provider or Provider()
    base = settings if settings is not None else {}
    # Read `base` LIVE on every call (never snapshotted) and default `image_gen_enabled` True
    # unless the test set it explicitly — so a test that mutates `base` mid-run is seen.
    def _current_settings():
        out = dict(base)
        out.setdefault("image_gen_enabled", True)
        return out
    tool = ImageTool(settings=_current_settings, servers=lambda: [SERVER],
                     transport=httpx.MockTransport(provider))
    tool.files = files
    return tool, provider


def _gen(path="assets/moss.png", **kw) -> ImageArgs:
    return ImageArgs(action="generate", prompt="moss", path=path, **kw)


def _request(provider, path):
    return next(r for r in provider.requests if r.url.path == path)


def test_sizes_keep_qwens_ratios_at_the_configured_long_edge():
    assert size_for("1:1", 1024) == (1024, 1024)
    assert size_for("16:9", 1024) == (1024, 576)
    assert size_for("9:16", 1024) == (576, 1024)
    assert all(v % 16 == 0 for a in ("4:3", "3:4", "3:2", "2:3") for v in size_for(a, 1024))


async def test_generate_writes_a_png_into_the_project_and_says_what_it_wrote(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "IMAGE_LONG_EDGE", 1024)
    tool, prov = _tool(tmp_path)
    out = await tool.run(_gen(aspect="16:9"))
    assert out["ok"] is True, out
    assert (out["path"], out["width"], out["height"]) == ("assets/moss.png", 1024, 576)
    assert Image.open(tmp_path / "proj" / "assets" / "moss.png").size == (1024, 576)
    assert json.loads(_request(prov, "/v1/images/generations").content)["size"] == "1024x576"


async def test_transparent_asks_for_a_transparent_background(tmp_path):
    tool, prov = _tool(tmp_path)
    await tool.run(_gen(transparent=True))
    assert json.loads(_request(prov, "/v1/images/generations").content)["background"] == "transparent"


async def test_the_files_tools_own_confinement_decides(tmp_path):
    asked: list = []
    tool, prov = _tool(tmp_path, asked=asked)
    outside = str(tmp_path / "elsewhere" / "x.png")
    out = await tool.run(_gen(path=outside))
    assert out["ok"] is False and "outside the project directory" in out["error"]
    assert asked == [outside]
    assert not any(r.url.path.startswith("/v1/") for r in prov.requests)


async def test_the_task_tree_is_refused(tmp_path):
    tool, _ = _tool(tmp_path)
    out = await tool.run(_gen(path=".glyph/blueprints/s1/x.png"))
    assert out["ok"] is False and "task tree" in out["error"]


async def test_a_path_that_is_not_a_png_is_refused(tmp_path):
    tool, _ = _tool(tmp_path)
    assert (await tool.run(_gen(path="assets/moss.jpg")))["ok"] is False


async def test_an_answer_that_is_not_an_image_is_never_reported_as_done(tmp_path):
    tool, _ = _tool(tmp_path, provider=Provider(image=b"not an image"))
    out = await tool.run(_gen())
    assert out["ok"] is False and "not an image" in out["error"]
    assert not (tmp_path / "proj" / "assets" / "moss.png").exists()


async def test_the_person_gets_a_preview_and_the_model_only_with_vision_on(tmp_path):
    tool, _ = _tool(tmp_path)
    off = await tool.run(_gen())
    assert "preview_b64" in off and "screenshot_b64" not in off
    assert max(Image.open(io.BytesIO(base64.b64decode(off["preview_b64"]))).size) <= 512
    tool2, _ = _tool(tmp_path, settings={"browser_vision": True})
    on = await tool2.run(_gen(path="assets/b.png"))
    assert "screenshot_b64" in on and "preview_b64" not in on


async def test_edit_sends_every_source_image(tmp_path):
    tool, prov = _tool(tmp_path)
    for name in ("a.png", "b.png"):
        (tmp_path / "proj" / name).write_bytes(_png(64, 64))
    out = await tool.run(ImageArgs(action="edit", prompt="combine", path="c.png", images=["a.png", "b.png"]))
    assert out["ok"] is True, out
    assert _request(prov, "/v1/images/edits").content.count(b'name="image"') == 2


async def test_edit_refuses_a_source_outside_the_project_or_missing(tmp_path):
    tool, _ = _tool(tmp_path)
    outside = tmp_path / "secret.png"
    outside.write_bytes(_png(8, 8))
    edit = lambda src: ImageArgs(action="edit", prompt="x", path="c.png", images=[src])
    assert (await tool.run(edit(str(outside))))["ok"] is False
    assert (await tool.run(edit("missing.png")))["ok"] is False


def _cmyk_jpeg(w: int, h: int) -> bytes:
    """A provider answer PNG cannot hold as-is: CMYK has no PNG encoding in Pillow."""
    buf = io.BytesIO()
    Image.new("CMYK", (w, h)).save(buf, format="JPEG")
    return buf.getvalue()


async def test_a_mode_png_cannot_hold_is_converted_or_the_old_file_survives_untouched(tmp_path):
    tool, _ = _tool(tmp_path, provider=Provider(image=_cmyk_jpeg(32, 32)))
    target = tmp_path / "proj" / "assets" / "moss.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    before = _png(16, 16)
    target.write_bytes(before)

    out = await tool.run(_gen())

    if out["ok"]:
        with Image.open(target) as img:
            img.load()
            assert img.mode in ("RGB", "RGBA")
    else:
        assert target.read_bytes() == before
    assert list(target.parent.glob("*.tmp")) == []


async def test_a_failed_encode_never_touches_the_existing_file_or_leaves_a_temp_file(tmp_path, monkeypatch):
    tool, _ = _tool(tmp_path)
    target = tmp_path / "proj" / "assets" / "moss.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    before = _png(16, 16)
    target.write_bytes(before)

    real_save = Image.Image.save

    def boom(self, fp, *a, **kw):
        if isinstance(fp, (str, os.PathLike)):
            raise OSError("disk full")
        return real_save(self, fp, *a, **kw)

    monkeypatch.setattr(Image.Image, "save", boom)

    out = await tool.run(_gen())

    assert out["ok"] is False
    assert target.read_bytes() == before
    assert list(target.parent.iterdir()) == [target]


async def test_transparent_is_reported_from_real_alpha_not_just_the_mode(tmp_path):
    def alpha_png(alpha: int) -> bytes:
        buf = io.BytesIO()
        Image.new("RGBA", (16, 16), (0, 0, 0, alpha)).save(buf, format="PNG")
        return buf.getvalue()

    tool, _ = _tool(tmp_path, provider=Provider(image=alpha_png(128)))
    out = await tool.run(_gen(path="assets/a.png"))
    assert out["ok"] is True and out["transparent"] is True

    tool2, _ = _tool(tmp_path, provider=Provider(image=alpha_png(255)))
    out2 = await tool2.run(_gen(path="assets/b.png"))
    assert out2["ok"] is True and out2["transparent"] is False


async def test_a_new_file_is_written_with_normal_permissions_not_owner_only(tmp_path):
    tool, _ = _tool(tmp_path)
    out = await tool.run(_gen())
    assert out["ok"] is True, out
    mode = (tmp_path / "proj" / "assets" / "moss.png").stat().st_mode & 0o777
    assert mode & 0o077, f"expected group/other read bits, got {oct(mode)}"
    assert mode != 0o600, f"a fresh image must not be owner-only, got {oct(mode)}"


async def test_a_resaved_file_keeps_its_existing_permissions(tmp_path):
    tool, _ = _tool(tmp_path)
    target = tmp_path / "proj" / "assets" / "moss.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(_png(8, 8))
    os.chmod(target, 0o640)

    out = await tool.run(_gen())

    assert out["ok"] is True, out
    assert target.stat().st_mode & 0o777 == 0o640


async def test_a_parent_path_segment_that_is_a_file_is_refused_not_raised(tmp_path):
    tool, _ = _tool(tmp_path)
    (tmp_path / "proj" / "assets").write_bytes(b"not a directory")

    out = await tool.run(_gen(path="assets/x.png"))

    assert out["ok"] is False and "error" in out


async def test_switching_off_mid_run_stops_the_next_call_before_it_reaches_the_server(tmp_path):
    """A run's registry is built once — its ImageTool outlives a settings save that switches image
    generation off. The SAME tool's next call must not reach the model server."""
    settings = {"image_gen_enabled": True}
    tool, prov = _tool(tmp_path, settings=settings)
    assert (await tool.run(_gen()))["ok"] is True
    settings["image_gen_enabled"] = False
    out2 = await tool.run(_gen(path="assets/b.png"))
    assert out2 == {"ok": False, "error": "image generation is not turned on"}
    assert len(prov.images()) == 1


async def test_edit_refuses_a_non_image_source_before_asking_the_server(tmp_path):
    tool, prov = _tool(tmp_path)
    (tmp_path / "proj" / "a.png").write_bytes(b"not an image")
    out = await tool.run(ImageArgs(action="edit", prompt="x", path="c.png", images=["a.png"]))
    assert out["ok"] is False and "not an image" in out["error"]
    assert prov.requests == []                 # not even the model list: a swap costs minutes


# ── on the model server (2026-10-10) ─────────────────────────────────────────────────────────

async def test_generate_on_the_server_names_its_image_model_and_sends_its_key(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "IMAGE_LONG_EDGE", 1024)
    tool, prov = _tool(tmp_path)
    out = await tool.run(_gen(path="art/tank.png"))
    assert out["ok"] is True, out
    gen = _request(prov, "/v1/images/generations")
    assert json.loads(gen.content)["model"] == "Qwen-Image-2.1"
    assert json.loads(gen.content)["size"] == "1024x1024"
    assert gen.headers["authorization"] == "Bearer sk-router"
    assert str(gen.url).startswith("http://router.invalid/v1/images/")


async def test_503_says_the_model_is_starting_or_unavailable(tmp_path):
    tool, _ = _tool(tmp_path, provider=Provider(status=503))
    out = await tool.run(_gen())
    assert out["ok"] is False and "starting or unavailable on Primary" in out["error"]


async def test_no_server_offers_images_says_so(tmp_path):
    tool, prov = _tool(tmp_path, provider=Provider(listing=[LISTING[0], LISTING[2]]))
    out = await tool.run(_gen())
    assert out == {"ok": False, "error": "no model server offers an image model"}
    assert prov.images() == []


async def test_an_attachment_is_an_edit_source(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path / "home"))
    folder = tmp_path / "home" / "attachments" / "s1"
    folder.mkdir(parents=True)
    (folder / "ref.png").write_bytes(_png(64, 64))
    token = gate.run_session.set("s1")
    try:
        tool, prov = _tool(tmp_path)
        out = await tool.run(ImageArgs(action="edit", prompt="like this", path="c.png",
                                       images=["attachment:ref.png"]))
    finally:
        gate.run_session.reset(token)
    assert out["ok"] is True, out
    assert _request(prov, "/v1/images/edits").content.count(b'name="image"') == 1


async def test_an_attachment_outside_this_conversation_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "GLYPH_HOME", str(tmp_path / "home"))
    token = gate.run_session.set("s1")
    try:
        tool, prov = _tool(tmp_path)
        out = await tool.run(ImageArgs(action="edit", prompt="x", path="a.png",
                                       images=["attachment:../other/ref.png"]))
    finally:
        gate.run_session.reset(token)
    assert out["ok"] is False and "attachment" in out["error"]
    assert prov.requests == []


async def test_a_glm_call_waits_while_the_image_renders(tmp_path):
    tool, prov = _tool(tmp_path, provider=Provider(delay=0.3))
    seen = []

    async def watch():
        while not prov.images():
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        seen.append((gate.waiting("primary", "GLM-5.3-Flash"), gate.waiting("primary", "Qwen3.8-Flash-Next")))
    w = asyncio.create_task(watch())
    out = await tool.run(_gen())
    await w
    assert out["ok"] is True, out
    assert seen == [("image", None)]               # GLM waits; Qwen fits beside the image model
    assert gate.waiting("primary", "GLM-5.3-Flash") is None


async def test_stop_mid_request_keeps_the_gate_until_the_server_answers(tmp_path):
    tool, prov = _tool(tmp_path, provider=Provider(delay=0.4))
    stopped = {"now": False}
    token = gate.run_stopped.set(lambda: stopped["now"])
    try:
        asyncio.get_running_loop().call_later(0.1, lambda: stopped.update(now=True))
        out = await asyncio.wait_for(tool.run(_gen()), 2)
    finally:
        gate.run_stopped.reset(token)
    assert out == {"ok": False, "error": "stopped"}
    assert gate.waiting("primary", "GLM-5.3-Flash") == "image"     # the router still renders
    await asyncio.sleep(0.5)
    assert gate.waiting("primary", "GLM-5.3-Flash") is None        # released once it answered
    assert not (tmp_path / "proj" / "assets" / "moss.png").exists()


# ── final review fixes ─────────────────────────────────────────────────────────────────────────

async def test_a_cancelled_call_keeps_the_gate_until_the_server_answers(tmp_path):
    """A cancel (a sub-agent branch stopped, the dispatcher's bound, shutdown) is not the Stop flag:
    the router renders on all the same, and GLM must not be sent into that render."""
    tool, prov = _tool(tmp_path, provider=Provider(delay=0.4))
    t = asyncio.create_task(tool.run(_gen()))
    while not prov.images():
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    t.cancel()
    try:
        await t
    except asyncio.CancelledError:
        pass
    assert gate.waiting("primary", "GLM-5.3-Flash") == "image"     # the router still renders
    await asyncio.sleep(0.5)
    assert gate.waiting("primary", "GLM-5.3-Flash") is None


async def test_time_waiting_at_the_gate_is_off_the_tools_clock(tmp_path):
    """A video holding the server must not use up the image call's own bound."""
    from glyph.agent.loop import _run_bounded_by_work
    tool, prov = _tool(tmp_path, provider=Provider(delay=0.1))
    released = asyncio.Event()

    async def video():
        async with gate.media("primary", "video"):
            await asyncio.sleep(0.8)
        released.set()
    v = asyncio.create_task(video())
    await asyncio.sleep(0.02)
    out = await _run_bounded_by_work(tool, _gen(), 0.6)
    await v
    assert out["ok"] is True, out


async def test_an_edit_takes_at_most_the_four_images_the_router_takes(tmp_path):
    tool, prov = _tool(tmp_path)
    for i in range(5):
        (tmp_path / "proj" / f"{i}.png").write_bytes(_png(32, 32))
    out = await tool.run(ImageArgs(action="edit", prompt="x", path="c.png", images=[f"{i}.png" for i in range(5)]))
    assert out["ok"] is False and "1-4 images" in out["error"]
    assert prov.requests == []


def test_transparent_is_described_as_best_effort():
    from glyph.plugins.images.tool import ImageArgs as A
    assert "if the image model supports it" in A.model_fields["transparent"].description


async def test_drain_gives_up_on_a_release_that_never_ends(monkeypatch):
    from glyph.plugins.images import tool as image_tool
    monkeypatch.setattr(image_tool, "DRAIN_WAIT_S", 0.1)
    never = asyncio.Event()
    image_tool._spawn(never.wait())
    await asyncio.wait_for(image_tool.drain(), 2)
    assert not image_tool._cleanups
