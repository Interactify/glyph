import json

import httpx
import pytest

from glyph.plugins.video.client import VideoClient, VideoError


def client(handler, key=""):
    return VideoClient("http://r/v1", key, transport=httpx.MockTransport(handler))


async def test_create_returns_the_job_and_sends_the_body():
    seen = {}

    def h(req):
        seen["url"], seen["body"] = str(req.url), json.loads(req.content)
        return httpx.Response(200, json={"id": "v1", "status": "queued"})

    job = await client(h).create("MiniMax-H3", "a fox", 5, "768x448", seed=3)
    assert job["id"] == "v1" and seen["url"] == "http://r/v1/videos"
    assert seen["body"] == {"model": "MiniMax-H3", "prompt": "a fox", "seconds": 5,
                            "size": "768x448", "seed": 3}


@pytest.mark.parametrize("status,kind", [(503, "unavailable"), (400, "invalid"), (404, "not_found")])
async def test_errors_map_to_kinds(status, kind):
    h = lambda req: httpx.Response(status, json={"error": {"message": "nope here"}})
    with pytest.raises(VideoError) as e:
        await client(h).create("m", "p", 5, "768x448")
    assert e.value.kind == kind and "nope here" in e.value.message


async def test_get_returns_failed_and_cancelled_jobs():
    for st in ("failed", "cancelled"):
        h = lambda req, st=st: httpx.Response(200, json={"id": "v", "status": st})
        assert (await client(h).get("v"))["status"] == st


async def test_download_writes_exact_bytes_and_leaves_no_part_file(tmp_path):
    blob = bytes(range(256)) * 1000
    h = lambda req: httpx.Response(200, content=blob)
    dest = tmp_path / "a.mp4"
    await client(h).download("v", dest)
    assert dest.read_bytes() == blob and not list(tmp_path.glob("*.part"))


async def test_download_409_is_not_ready(tmp_path):
    h = lambda req: httpx.Response(409, json={"error": {"message": "x"}})
    with pytest.raises(VideoError) as e:
        await client(h).download("v", tmp_path / "a.mp4")
    assert (e.value.kind, e.value.message) == ("invalid", "not ready")
    assert not (tmp_path / "a.mp4").exists()


async def test_cancel_posts_an_empty_object():
    seen = {}

    def h(req):
        seen["m"], seen["u"], seen["b"] = req.method, req.url.path, json.loads(req.content)
        return httpx.Response(200, json={"id": "v", "status": "cancelled"})

    assert (await client(h).cancel("v"))["status"] == "cancelled"
    assert seen == {"m": "POST", "u": "/v1/videos/v/cancel", "b": {}}


async def test_delete_swallows_errors():
    def boom(req):
        raise httpx.ConnectError("down")
    await client(boom).delete("v")
    await client(lambda req: httpx.Response(500)).delete("v")


async def test_models_returns_entries_and_concurrent_kinds():
    h = lambda req: httpx.Response(200, json={"data": [{"id": "a", "kind": "llm"}],
                                              "concurrent_kinds": False})
    assert await client(h).models() == ([{"id": "a", "kind": "llm"}], False)
    h2 = lambda req: httpx.Response(200, json={"data": []})
    assert await client(h2).models() == ([], None)


async def test_network_error_and_key_header():
    def boom(req):
        raise httpx.ConnectError("down")
    with pytest.raises(VideoError) as e:
        await client(boom).get("v")
    assert e.value.kind == "network"
    auth = []
    ok = lambda req: (auth.append(req.headers.get("authorization")), httpx.Response(200, json={}))[1]
    await client(ok).get("v")
    await client(ok, key="k").get("v")
    assert auth == [None, "Bearer k"]


@pytest.mark.parametrize("base", ["http://r", "http://r/", "http://r/v1/", "http://r/v1"])
async def test_base_url_forms_reach_the_same_path(base):
    seen = []
    h = lambda req: (seen.append(req.url.path), httpx.Response(200, json={}))[1]
    await VideoClient(base, transport=httpx.MockTransport(h)).get("v")
    assert seen == ["/v1/videos/v"]


async def test_download_404_is_not_found(tmp_path):
    h = lambda req: httpx.Response(404, json={"error": {"message": "gone"}})
    with pytest.raises(VideoError) as e:
        await client(h).download("v", tmp_path / "a.mp4")
    assert e.value.kind == "not_found" and not (tmp_path / "a.mp4").exists()


async def test_a_stream_that_dies_midway_leaves_no_part_file(tmp_path):
    class Dies(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"x" * 1000
            raise httpx.ReadError("dropped")

    h = lambda req: httpx.Response(200, stream=Dies())
    with pytest.raises(VideoError) as e:
        await client(h).download("v", tmp_path / "a.mp4")
    assert e.value.kind == "network"
    assert not (tmp_path / "a.mp4").exists() and not list(tmp_path.glob("*.part"))
