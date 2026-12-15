"""Network-access auth primitives — password hashing (stdlib pbkdf2, no new dependency) and a
loopback check. Pure + dependency-free so they are trivially unit-tested."""
from __future__ import annotations

import hashlib
import hmac
import secrets

_ITERS = 240_000
_LOOPBACK = {"127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _ITERS)
    return f"pbkdf2${_ITERS}${salt.hex()}${h.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt_hex, hash_hex = stored.split("$")
        if algo != "pbkdf2" or int(iters) < 100_000:  # reject a downgraded work factor
            return False
        h = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters))
        return hmac.compare_digest(h.hex(), hash_hex)
    except (ValueError, AttributeError, TypeError):
        return False


def is_loopback(host: str | None) -> bool:
    return (host or "") in _LOOPBACK


def peer_is_loopback(conn) -> bool:
    """`is_loopback` for a live request or socket — never true for one `tailscale serve` carried
    (glyph/phone/proxied.py), whose peer is 127.0.0.1 by construction."""
    from glyph.phone.proxied import is_proxied
    if is_proxied(conn.scope):
        return False
    return is_loopback(conn.client.host if conn.client else None)


def effective_bind_host(network_on: bool, has_credentials: bool, default_host: str) -> str:
    """Return the uvicorn bind host: 0.0.0.0 only when network is on AND credentials exist."""
    return "0.0.0.0" if (network_on and has_credentials) else default_host
