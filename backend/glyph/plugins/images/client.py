"""Speak the OpenAI images API to a URL. Knows nothing about Qwen or about who runs the server —
the local server and a hosted provider are the same thing to this module (spec §5.2)."""
from __future__ import annotations

import base64
import binascii
from typing import Optional

import httpx


class ImageError(Exception):
    """A request that did not produce an image. The message names the URL and what came back;
    `status` is the HTTP status when the server answered one (a 503: the model is starting)."""

    def __init__(self, message: str, status: Optional[int] = None):
        super().__init__(message)
        self.status = status


def _base(url: str) -> str:
    u = url.strip().rstrip("/")
    return u[:-3] if u.endswith("/v1") else u


def _headers(api_key: str) -> dict:
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


async def _image_from(c: httpx.AsyncClient, endpoint: str, r: httpx.Response) -> bytes:
    if r.status_code != 200:
        raise ImageError(f"{endpoint} answered {r.status_code}: {r.text[:300]}", status=r.status_code)
    try:
        item = r.json()["data"][0]
    except (ValueError, KeyError, IndexError, TypeError):
        raise ImageError(f"{endpoint} answered without an image: {r.text[:300]}")
    if not isinstance(item, dict):
        raise ImageError(f"{endpoint} answered without an image: {r.text[:300]}")
    if item.get("b64_json"):
        try:
            return base64.b64decode(item["b64_json"])
        except (binascii.Error, ValueError):
            raise ImageError(f"{endpoint} answered with an image that is not valid base64")
    if item.get("url"):
        got = await c.get(item["url"])
        if got.status_code != 200:
            raise ImageError(f"could not fetch the image {endpoint} pointed to: {got.status_code}")
        return got.content
    raise ImageError(f"{endpoint} answered without an image: {r.text[:300]}")


async def _send(url: str, path: str, timeout: float, transport, **request) -> bytes:
    endpoint = f"{_base(url)}{path}"
    try:
        async with httpx.AsyncClient(timeout=timeout, transport=transport) as c:
            r = await c.post(endpoint, **request)
            return await _image_from(c, endpoint, r)
    except httpx.InvalidURL as exc:
        raise ImageError(f"{url} is not a valid URL: {exc}") from exc
    except httpx.ConnectError as exc:
        raise ImageError(f"could not connect to {url}: {exc}") from exc
    except httpx.TimeoutException as exc:
        raise ImageError(f"{url} did not answer within {int(timeout)} s") from exc
    except httpx.HTTPError as exc:          # e.g. the connection dropped mid-answer
        raise ImageError(f"{url}: {type(exc).__name__}: {exc}") from exc


async def generate(url: str, *, prompt: str, size: str, background: str = "auto",
                   seed: Optional[int] = None, api_key: str = "", model: str = "",
                   timeout: float = 900.0, transport=None) -> bytes:
    body: dict = {"prompt": prompt, "size": size, "n": 1, "response_format": "b64_json"}
    if background != "auto":             # left out when not asked for: not every provider takes it
        body["background"] = background
    if seed is not None:
        body["seed"] = seed
    if model:
        body["model"] = model
    return await _send(url, "/v1/images/generations", timeout, transport,
                       json=body, headers=_headers(api_key))


async def edit(url: str, *, prompt: str, images: list[bytes], size: Optional[str] = None,
               background: str = "auto", seed: Optional[int] = None, api_key: str = "",
               model: str = "", timeout: float = 900.0, transport=None) -> bytes:
    data: dict = {"prompt": prompt}
    if size:
        data["size"] = size
    if background != "auto":
        data["background"] = background
    if seed is not None:
        data["seed"] = str(seed)
    if model:
        data["model"] = model
    files = [("image", (f"image{i}.png", b, "image/png")) for i, b in enumerate(images)]
    return await _send(url, "/v1/images/edits", timeout, transport,
                       data=data, files=files, headers=_headers(api_key))


async def probe(url: str, path: str, *, api_key: str = "", timeout: float = 5.0,
                transport=None) -> Optional[dict]:
    """GET one of the local server's own endpoints (`/health`, `/status`). None when the provider has
    no such endpoint or nothing answers — not an error: a hosted provider simply has neither."""
    try:
        async with httpx.AsyncClient(timeout=timeout, transport=transport) as c:
            r = await c.get(f"{_base(url)}{path}", headers=_headers(api_key))
    except (httpx.HTTPError, httpx.InvalidURL):
        return None
    if r.status_code != 200:
        return None
    try:
        return r.json()
    except ValueError:
        return None
