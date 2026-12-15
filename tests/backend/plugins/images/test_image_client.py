"""The client speaks the OpenAI images API to a URL and knows no provider. Driven with httpx's
MockTransport, which records exactly what would have gone over the wire."""
import base64
import io
import json

import httpx
import pytest
from PIL import Image

from glyph.plugins.images import client
from glyph.plugins.images.client import ImageError


def _png(w=32, h=16) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h)).save(buf, format="PNG")
    return buf.getvalue()


class Wire:
    def __init__(self, respond=None):
        self.requests: list[httpx.Request] = []
        self.respond = respond or (lambda req: httpx.Response(
            200, json={"data": [{"b64_json": base64.b64encode(_png()).decode()}]}))

    def __call__(self, request):
        self.requests.append(request)
        return self.respond(request)

    @property
    def transport(self):
        return httpx.MockTransport(self)


async def test_generate_posts_the_openai_shape_and_returns_the_png():
    w = Wire()
    png = await client.generate("http://img.local:9", prompt="moss", size="1024x576", transport=w.transport)
    assert png == _png()
    req = w.requests[0]
    assert str(req.url) == "http://img.local:9/v1/images/generations"
    assert json.loads(req.content) == {"prompt": "moss", "size": "1024x576", "n": 1,
                                       "response_format": "b64_json"}
    assert "authorization" not in req.headers


@pytest.mark.parametrize("url", ["http://img.local:9/v1", "http://img.local:9/", "http://img.local:9/v1/"])
async def test_a_base_url_with_or_without_v1_reaches_the_same_endpoint(url):
    w = Wire()
    await client.generate(url, prompt="x", size="256x256", transport=w.transport)
    assert str(w.requests[0].url) == "http://img.local:9/v1/images/generations"


async def test_a_hosted_provider_gets_its_key_model_background_and_seed():
    w = Wire()
    await client.generate("https://api.example.com", prompt="x", size="1024x1024",
                          background="transparent", api_key="sk-test", model="some-image-model",
                          seed=7, transport=w.transport)
    req = w.requests[0]
    assert req.headers["authorization"] == "Bearer sk-test"
    body = json.loads(req.content)
    assert body["model"] == "some-image-model"
    assert body["background"] == "transparent"
    assert body["seed"] == 7


async def test_a_provider_that_answers_with_a_url_is_followed():
    def respond(req):
        if req.url.path == "/v1/images/generations":
            return httpx.Response(200, json={"data": [{"url": "http://cdn.example/x.png"}]})
        return httpx.Response(200, content=_png(8, 8))

    png = await client.generate("http://img.local", prompt="x", size="256x256",
                                transport=httpx.MockTransport(respond))
    assert png == _png(8, 8)


async def test_an_error_answer_names_the_url_and_what_came_back():
    w = Wire(lambda req: httpx.Response(401, text='{"error":"invalid api key"}'))
    with pytest.raises(ImageError, match="401.*invalid api key"):
        await client.generate("http://img.local", prompt="x", size="256x256", transport=w.transport)


async def test_a_refused_connection_names_the_url():
    def respond(req):
        raise httpx.ConnectError("refused", request=req)

    with pytest.raises(ImageError, match="could not connect to http://img.local"):
        await client.generate("http://img.local", prompt="x", size="256x256",
                              transport=httpx.MockTransport(respond))


async def test_edit_sends_every_image_as_its_own_part():
    w = Wire()
    await client.edit("http://img.local", prompt="combine", images=[_png(), _png(), _png()],
                      size="512x512", transport=w.transport)
    req = w.requests[0]
    assert req.url.path == "/v1/images/edits"
    assert req.content.count(b'name="image"') == 3
    assert b'name="prompt"' in req.content


async def test_probe_is_none_when_the_provider_has_no_such_endpoint():
    w = Wire(lambda req: httpx.Response(404))
    assert await client.probe("http://img.local", "/status", transport=w.transport) is None


async def test_probe_is_none_when_nothing_answers():
    def respond(req):
        raise httpx.ConnectError("refused", request=req)

    assert await client.probe("http://img.local", "/health", transport=httpx.MockTransport(respond)) is None


async def test_probe_returns_what_the_server_says():
    w = Wire(lambda req: httpx.Response(200, json={"state": "ready"}))
    assert await client.probe("http://img.local", "/health", transport=w.transport) == {"state": "ready"}


async def test_corrupt_b64_json_is_an_image_error():
    w = Wire(lambda req: httpx.Response(200, json={"data": [{"b64_json": "not-valid-base64!!!"}]}))
    with pytest.raises(ImageError, match="is not valid base64"):
        await client.generate("http://img.local", prompt="x", size="256x256", transport=w.transport)


async def test_non_dict_data_item_is_an_image_error():
    w = Wire(lambda req: httpx.Response(200, json={"data": ["oops"]}))
    with pytest.raises(ImageError, match="answered without an image"):
        await client.generate("http://img.local", prompt="x", size="256x256", transport=w.transport)


async def test_malformed_base_url_in_generate_is_an_image_error():
    with pytest.raises(ImageError, match="not a valid URL"):
        await client.generate("http://[::1", prompt="x", size="256x256")


async def test_malformed_base_url_in_probe_is_none():
    assert await client.probe("http://[::1", "/health") is None


async def test_valid_base64_with_trailing_newline_decodes():
    valid_png_b64 = base64.b64encode(_png()).decode() + "\n"
    w = Wire(lambda req: httpx.Response(200, json={"data": [{"b64_json": valid_png_b64}]}))
    png = await client.generate("http://img.local", prompt="x", size="256x256", transport=w.transport)
    assert png == _png()


async def test_valid_base64_wrapped_across_lines_decodes():
    # base64.encodebytes adds newlines every 76 characters, like MIME base64
    valid_png_b64 = base64.encodebytes(_png()).decode()  # includes trailing \n
    w = Wire(lambda req: httpx.Response(200, json={"data": [{"b64_json": valid_png_b64}]}))
    png = await client.generate("http://img.local", prompt="x", size="256x256", transport=w.transport)
    assert png == _png()
