import httpx
import pytest

from glyph.model_servers import ModelServer
from glyph.media import discovery
from glyph.media.discovery import exclusive_for, find, offers

LLM = {"id": "qwen", "kind": "llm"}
VID = {"id": "MiniMax-H3", "kind": "video"}


@pytest.fixture(autouse=True)
def _clean():
    discovery.reset()
    yield
    discovery.reset()


class Router:
    def __init__(self, routes):
        self.routes, self.calls = routes, {}

    def __call__(self, req):
        host = req.url.host
        self.calls[host] = self.calls.get(host, 0) + 1
        r = self.routes[host]
        if isinstance(r, Exception):
            raise r
        return httpx.Response(200, json=r)


def srv(i):
    return ModelServer(id=i, name=i, base_url=f"http://{i}/v1")


def tr(routes):
    r = Router(routes)
    return r, httpx.MockTransport(r)


async def test_first_server_with_video_wins_and_none_gives_none():
    _, t = tr({"a": {"data": [LLM]}, "b": {"data": [LLM, {"id": "x", "kind": "video"}, VID]}})
    f = await find("video", [srv("a"), srv("b")], transport=t)
    assert (f.server.id, f.model) == ("b", "x")
    discovery.reset()
    _, t = tr({"a": {"data": [LLM]}})
    assert await find("video", [srv("a")], transport=t) is None


@pytest.mark.parametrize("extra", [{"concurrent_kinds": False}, {}, {"concurrent_kinds": True}])
async def test_a_mixed_server_without_per_model_flags_is_exclusive_whatever_concurrent_kinds_says(extra):
    """`concurrent_kinds` is true when SOME chat model fits beside the video; it cannot say which,
    and a call to one that does not would hang behind the render. Better to wait than to hang."""
    _, t = tr({"a": {"data": [LLM, VID], **extra}})
    f = await find("video", [srv("a")], transport=t)
    assert f.exclusive is True and exclusive_for("a") is True and exclusive_for("a", "qwen") is True


async def test_the_per_model_flag_decides_for_that_model():
    qwen = {"id": "qwen", "kind": "llm", discovery._flag_field("video"): True}
    glm = {"id": "glm", "kind": "llm", discovery._flag_field("video"): False}
    old = {"id": "old", "kind": "llm"}
    _, t = tr({"a": {"data": [qwen, glm, old, VID], "concurrent_kinds": True}})
    f = await find("video", [srv("a")], transport=t)
    assert exclusive_for("a", "qwen") is False
    assert exclusive_for("a", "glm") is True
    assert exclusive_for("a", "old") is True             # no flag: the conservative default
    assert exclusive_for("a", "unlisted") is True        # not listed: the server's default
    assert exclusive_for("a") is True
    assert f.exclusive is True and f.waiting_models == ["glm", "old"]


async def test_a_server_whose_every_chat_model_fits_is_not_reported_exclusive():
    qwen = {"id": "qwen", "kind": "llm", discovery._flag_field("video"): True}
    _, t = tr({"a": {"data": [qwen, VID]}})
    f = await find("video", [srv("a")], transport=t)
    assert f.exclusive is False and f.waiting_models == []
    assert exclusive_for("a", "qwen") is False
    assert exclusive_for("a", "other") is True           # a call the router does not list still waits


async def test_a_flag_that_is_not_a_boolean_is_no_flag():
    weird = {"id": "qwen", "kind": "llm", discovery._flag_field("video"): "yes"}
    _, t = tr({"a": {"data": [weird, VID]}})
    await find("video", [srv("a")], transport=t)
    assert exclusive_for("a", "qwen") is True


async def test_a_flag_on_a_server_without_video_changes_nothing():
    qwen = {"id": "qwen", "kind": "llm", discovery._flag_field("video"): False}
    _, t = tr({"a": {"data": [qwen]}})
    await find("video", [srv("a")], transport=t)
    assert exclusive_for("a", "qwen") is False


async def test_video_only_server_is_not_exclusive():
    _, t = tr({"a": {"data": [VID]}})
    assert (await find("video", [srv("a")], transport=t)).exclusive is False
    assert exclusive_for("a") is False and exclusive_for("unknown") is False


async def test_cache_is_reused_for_60s_then_refreshed():
    clock = [1000.0]
    r, t = tr({"a": {"data": [LLM, VID]}})
    for dt in (0, 59):
        clock[0] = 1000.0 + dt
        await find("video", [srv("a")], now=lambda: clock[0], transport=t)
    assert r.calls["a"] == 1
    clock[0] = 1061.0
    await find("video", [srv("a")], now=lambda: clock[0], transport=t)
    assert r.calls["a"] == 2


async def test_unreachable_server_is_skipped():
    _, t = tr({"a": httpx.ConnectError("down"), "b": {"data": [VID]}})
    assert (await find("video", [srv("a"), srv("b")], transport=t)).server.id == "b"


async def test_a_failing_read_keeps_the_last_known_result_for_ten_minutes():
    clock = [0.0]
    routes = {"a": {"data": [LLM, VID]}}
    r, t = tr(routes)
    now = lambda: clock[0]
    assert (await find("video", [srv("a")], now=now, transport=t)).exclusive
    routes["a"] = httpx.ReadTimeout("rendering")
    clock[0] = 120.0
    f = await find("video", [srv("a")], now=now, transport=t)
    assert f is not None and f.model == "MiniMax-H3" and exclusive_for("a")
    clock[0] = 599.0
    assert await find("video", [srv("a")], now=now, transport=t) is not None
    clock[0] = 700.0           # older than 10 minutes since the last good answer
    assert await find("video", [srv("a")], now=now, transport=t) is None
    assert exclusive_for("a") is False


async def test_exclusive_for_keeps_the_verdict_however_long_nothing_asks():
    clock = [0.0]
    _, t = tr({"a": {"data": [LLM, VID]}})
    await find("video", [srv("a")], now=lambda: clock[0], transport=t)
    clock[0] = 900.0                   # 15 minutes, no find_video in between
    assert exclusive_for("a") is True


async def test_an_edited_url_drops_the_old_verdict():
    _, t = tr({"a": {"data": [LLM, VID]}, "b": {"data": [LLM]}})
    await find("video", [srv("a")], transport=t)
    assert exclusive_for("a")
    await find("video", [ModelServer(id="a", name="a", base_url="http://b/v1")], transport=t)
    assert exclusive_for("a") is False


async def test_every_server_is_read_so_a_later_mixed_one_is_gated():
    r, t = tr({"a": {"data": [VID]}, "b": {"data": [LLM, VID]}})
    f = await find("video", [srv("a"), srv("b")], transport=t)
    assert f.server.id == "a"
    assert r.calls == {"a": 1, "b": 1} and exclusive_for("b") is True


async def test_a_removed_server_is_forgotten():
    _, t = tr({"a": {"data": [LLM]}, "b": {"data": [LLM, VID]}})
    await find("video", [srv("a"), srv("b")], transport=t)
    assert exclusive_for("b")
    await find("video", [srv("a")], transport=t)
    assert exclusive_for("b") is False


async def test_fresh_ignores_the_cache():
    routes = {"a": {"data": [LLM, VID]}}
    r, t = tr(routes)
    await find("video", [srv("a")], transport=t)
    routes["a"] = {"data": [{**LLM, discovery._flag_field("video"): True}, VID]}
    await find("video", [srv("a")], transport=t)
    assert r.calls["a"] == 1 and exclusive_for("a", "qwen")
    await find("video", [srv("a")], transport=t, fresh=True)
    assert r.calls["a"] == 2 and exclusive_for("a", "qwen") is False


async def test_offers_video_says_unknown_until_every_server_answered():
    assert discovery.offers("video", [srv("a")]) is None
    _, t = tr({"a": {"data": [LLM]}, "b": httpx.ConnectError("down")})
    await find("video", [srv("a"), srv("b")], transport=t)
    assert discovery.offers("video", [srv("a"), srv("b")]) is None     # b never answered
    assert discovery.offers("video", [srv("a")]) is False
    discovery.reset()
    _, t = tr({"a": {"data": [VID]}})
    await find("video", [srv("a")], transport=t)
    assert discovery.offers("video", [srv("a")]) is True


# ── every media kind from one listing (images from the server, 2026-10-10) ─────────────────────

LISTING = [
    {"id": "GLM-5.3-Flash", "kind": "llm", "concurrent_with_video": False, "concurrent_with_image": False},
    {"id": "Qwen3.8-Flash-Next", "kind": "llm", "concurrent_with_video": True, "concurrent_with_image": True},
    {"id": "MiniMax-H3", "kind": "video"},
    {"id": "Qwen-Image-2.1", "kind": "image"},
]


async def test_one_listing_gives_both_kinds_and_each_chat_models_own_flag():
    _, t = tr({"a": {"data": LISTING}})
    img = await find("image", [srv("a")], transport=t)
    vid = await find("video", [srv("a")], transport=t)
    assert (img.model, vid.model) == ("Qwen-Image-2.1", "MiniMax-H3")
    assert img.waiting_models == ["GLM-5.3-Flash"] and img.exclusive
    assert exclusive_for("a", "GLM-5.3-Flash", "image") is True
    assert exclusive_for("a", "Qwen3.8-Flash-Next", "image") is False


async def test_a_model_free_beside_video_can_still_wait_for_an_image():
    listing = [{"id": "m", "kind": "llm", "concurrent_with_video": True, "concurrent_with_image": False},
               {"id": "V", "kind": "video"}, {"id": "I", "kind": "image"}]
    _, t = tr({"a": {"data": listing}})
    await find("image", [srv("a")], transport=t)
    assert exclusive_for("a", "m", "video") is False
    assert exclusive_for("a", "m", "image") is True


async def test_offers_reads_the_kind_from_the_cache():
    assert offers("image", [srv("a")]) is None                    # unknown is not a no
    _, t = tr({"a": {"data": [{"id": "V", "kind": "video"}]}})
    await find("video", [srv("a")], transport=t)
    assert offers("video", [srv("a")]) is True
    assert offers("image", [srv("a")]) is False                   # answered, and has none


async def test_a_server_with_only_an_image_model_is_not_exclusive_for_video():
    _, t = tr({"a": {"data": [LLM, {"id": "I", "kind": "image"}]}})
    assert await find("video", [srv("a")], transport=t) is None
    assert exclusive_for("a", "qwen", "video") is False
    assert exclusive_for("a", "qwen", "image") is True            # no flag: the conservative default
