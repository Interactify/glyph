"""Boot/smoke check for the gate: does the app still SERVE after a fix? A lightweight HTTP GET against
the project's preview URL — much cheaper than launching a browser per fix, and enough to catch a change
that breaks the app booting (500s, a crash on startup, a broken build the dev server won't serve). This
is the blog's "lifecycle validation" analogue; it most helps the subjective tier, whose only other gate
is suite-green + scoped."""
from __future__ import annotations


async def http_boot_smoke(url: str) -> dict:
    """{'passed': bool, 'output': str}. A 2xx/3xx means the app serves; a 4xx/5xx or a connection
    failure means it doesn't. An empty URL is a no-op pass (nothing to smoke)."""
    if not url:
        return {"passed": True, "output": "no preview URL — smoke skipped"}
    try:
        import httpx
        async with httpx.AsyncClient(follow_redirects=True, timeout=10) as c:
            r = await c.get(url)
        ok = 200 <= r.status_code < 400
        return {"passed": ok, "output": f"GET {url} -> {r.status_code}"}
    except Exception as e:                              # connection refused / DNS / timeout → not serving
        return {"passed": False, "output": f"GET {url} failed: {e}"}


async def address_answers(url: str, timeout: float = 3.0) -> bool | None:
    """Is anything listening on `url`'s host and port? True when a connection is accepted, False when
    nothing listens on any address the host resolves to, None when it cannot be told (a timeout, a
    name that does not resolve).

    A connection, not a request: an HTTPS dev server with a local CA, or one that compiles for a
    minute before its first byte, is alive, and an HTTP client that judged the certificate or waited
    for a response called both dead. Every resolved address is tried, under one deadline: `localhost`
    is ::1 and 127.0.0.1, and a dev server on one of them refuses the other — Python reports the pair
    as one combined error with no errno, which read as "cannot tell"."""
    import asyncio
    import errno
    import socket
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(url or "")
        host = parts.hostname
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return None
    if not host:
        return None
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    try:
        async with asyncio.timeout(timeout):
            infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, asyncio.TimeoutError):
        return None
    not_there = {errno.ECONNREFUSED, errno.EADDRNOTAVAIL, errno.ENETUNREACH, errno.EHOSTUNREACH}
    unknown = False
    for family, _type, proto, _name, addr in infos:
        left = deadline - loop.time()
        if left <= 0:
            return None
        try:
            async with asyncio.timeout(left):
                _reader, writer = await asyncio.open_connection(addr[0], addr[1], family=family,
                                                                proto=proto)
        except asyncio.TimeoutError:
            return None
        except OSError as e:
            if e.errno not in not_there:
                unknown = True
            continue
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return True
    return None if unknown or not infos else False
