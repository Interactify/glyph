# tests/backend/test_auth.py
from glyph.auth import effective_bind_host, hash_password, is_loopback, verify_password


def test_hash_verify_roundtrip():
    h = hash_password("hemmelig123")
    assert h.startswith("pbkdf2$") and "hemmelig123" not in h
    assert verify_password("hemmelig123", h) is True
    assert verify_password("forkert", h) is False


def test_verify_handles_garbage():
    assert verify_password("x", "") is False
    assert verify_password("x", "not-a-hash") is False


def test_is_loopback():
    assert is_loopback("127.0.0.1") is True
    assert is_loopback("::1") is True
    assert is_loopback("localhost") is True
    assert is_loopback("::ffff:127.0.0.1") is True
    assert is_loopback("192.168.1.20") is False
    assert is_loopback(None) is False


def test_effective_bind_host():
    assert effective_bind_host(True, True, "127.0.0.1") == "0.0.0.0"
    assert effective_bind_host(True, False, "127.0.0.1") == "127.0.0.1"
    assert effective_bind_host(False, True, "127.0.0.1") == "127.0.0.1"
    assert effective_bind_host(False, False, "127.0.0.1") == "127.0.0.1"


def test_verify_rejects_downgraded_work_factor():
    from glyph.auth import hash_password, verify_password
    h = hash_password("hemmelig123")
    # an attacker-supplied stored hash with a tiny iteration count must NOT verify
    _, _, salt, digest = h.split("$")
    assert verify_password("hemmelig123", f"pbkdf2$1$={salt}${digest}".replace("=", "")) is False
    assert verify_password(None, h) is False   # non-str password → False, no raise
