"""Speak the router's OpenAI-videos API to a URL. Knows nothing about who runs the server."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import httpx

#: A POST waits while the router stops the chat model and starts the video server: MiniMax-H3 on both
#: Sparks takes ~195 s cold (2026-11-11), and the router gives a start up to 600 s (load_timeout_s).
CREATE_TIMEOUT = 660.0
TIMEOUT = 30.0
CHUNK = 64 * 1024

_KINDS = {400: "invalid", 404: "not_found", 409: "invalid", 503: "unavailable"}


class VideoError(Exception):
    """A request that did not produce what was asked. `kind` is one of unavailable|invalid|
    not_found|failed|cancelled|timeout|network."""

    def __init__(self, kind: str, message: str):
        super().__init__(f"{kind}: {message}")
        self.kind = kind
        self.message = message


def _message(r: httpx.Response) -> str:
    try:
        err = r.json().get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
    except (ValueError, AttributeError):
        pass
    return r.text[:300] or f"HTTP {r.status_code}"


def _raise_for(r: httpx.Response, url: str) -> None:
    if r.status_code < 400:
        return
    kind = _KINDS.get(r.status_code, "unavailable" if r.status_code >= 500 else "invalid")
    raise VideoError(kind, _message(r) if r.status_code != 503 else f"{url}: {_message(r)}")


class VideoClient:
    def __init__(self, base_url: str, api_key: str = "", transport=None):
        u = base_url.strip().rstrip("/")
        self._root = u[:-3] if u.endswith("/v1") else u
        self._key = api_key
        self._transport = transport

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self._key}"} if self._key else {}

    def _url(self, path: str) -> str:
        return f"{self._root}/v1{path}"

    async def _call(self, method: str, path: str, timeout: float = TIMEOUT, **kw) -> httpx.Response:
        url = self._url(path)
        try:
            async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as c:
                r = await c.request(method, url, headers=self._headers(), **kw)
        except httpx.TimeoutException as exc:
            raise VideoError("timeout", f"{url} did not answer within {int(timeout)} s") from exc
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise VideoError("network", f"{url}: {type(exc).__name__}: {exc}") from exc
        return r

    async def _json(self, method: str, path: str, timeout: float = TIMEOUT, **kw):
        r = await self._call(method, path, timeout, **kw)
        _raise_for(r, self._url(path))
        try:
            return r.json()
        except ValueError as exc:
            raise VideoError("invalid", f"{self._url(path)} answered with something that is not JSON") from exc

    async def create(self, model: str, prompt: str, seconds, size: Optional[str],
                     seed: Optional[int] = None, *, input_reference: Optional[str] = None,
                     last_frame: Optional[str] = None, image_fit: Optional[str] = None,
                     references: Optional[list[dict]] = None) -> dict:
        """`size` None leaves it to the router: with an image, the image's own aspect. The images
        are data URLs — the router refuses a remote URL. `references`: [{data (a data URL), name,
        label?, audio?}] in order (reference mode)."""
        body: dict = {"model": model, "prompt": prompt, "seconds": seconds}
        if size is not None:
            body["size"] = size
        if seed is not None:
            body["seed"] = seed
        if input_reference is not None:
            body["input_reference"] = input_reference
        if last_frame is not None:
            body["last_frame"] = last_frame
        if image_fit is not None and (input_reference is not None or last_frame is not None):
            body["image_fit"] = image_fit
        if references:
            body["references"] = references
        return await self._json("POST", "/videos", CREATE_TIMEOUT, json=body)

    async def get(self, job_id: str) -> dict:
        return await self._json("GET", f"/videos/{job_id}")

    async def cancel(self, job_id: str) -> dict:
        return await self._json("POST", f"/videos/{job_id}/cancel", json={})

    async def delete(self, job_id: str) -> None:
        try:
            await self._call("DELETE", f"/videos/{job_id}")
        except Exception:     # best effort: the router drops a job with its video server anyway
            pass

    async def download(self, job_id: str, dest: Path) -> None:
        url = self._url(f"/videos/{job_id}/content")
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT, transport=self._transport) as c:
                async with c.stream("GET", url, headers=self._headers()) as r:
                    if r.status_code == 409:
                        raise VideoError("invalid", "not ready")
                    if r.status_code >= 400:
                        await r.aread()
                        _raise_for(r, url)
                    tmp = Path(str(dest) + ".part")
                    try:
                        with tmp.open("wb") as f:
                            async for chunk in r.aiter_bytes(CHUNK):
                                f.write(chunk)
                        tmp.replace(dest)
                    finally:
                        tmp.unlink(missing_ok=True)
        except httpx.TimeoutException as exc:
            raise VideoError("timeout", f"{url} did not answer within {int(TIMEOUT)} s") from exc
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            raise VideoError("network", f"{url}: {type(exc).__name__}: {exc}") from exc

    async def models(self) -> tuple[list[dict], Optional[bool]]:
        data = await self._json("GET", "/models")
        if not isinstance(data, dict):
            raise VideoError("invalid", f"{self._url('/models')} answered with an unexpected shape")
        entries = [e for e in (data.get("data") or []) if isinstance(e, dict)]
        ck = data.get("concurrent_kinds")
        return entries, ck if isinstance(ck, bool) else None
