"""One encrypted Web Push to one device. The push service is a REAL local HTTP receiver that records
what it was sent, so the body can be decrypted the way a browser would — a mocked `webpush` could not
show that the bytes on the wire are the payload and nothing else."""
from __future__ import annotations

import base64
import asyncio
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import http_ece
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from glyph import server
from glyph.phone import push


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class Receiver:
    def __init__(self):
        self.got: list[dict] = []
        self.status: dict[str, int] = {}
        self.delay: dict[str, float] = {}
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.got.append({"path": self.path, "headers": dict(self.headers.items()), "body": body})
                time.sleep(outer.delay.get(self.path, 0))
                self.send_response(outer.status.get(self.path, 201))
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]

    def device(self, name: str) -> dict:
        """A browser's subscription: its own P-256 key and auth secret, kept to decrypt with."""
        key = ec.generate_private_key(ec.SECP256R1())
        auth = os.urandom(16)
        point = key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        return {"id": name, "endpoint": f"http://127.0.0.1:{self.port}/push/{name}",
                "p256dh": _b64(point), "auth": _b64(auth), "origin_url": "https://mac.tail1234.ts.net",
                "_key": key, "_auth": auth}

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)


@pytest.fixture
def rx():
    r = Receiver()
    try:
        yield r
    finally:
        r.close()


def _public(sub: dict) -> dict:
    return {k: v for k, v in sub.items() if not k.startswith("_")}


async def test_a_push_arrives_encrypted_and_decrypts_to_the_payload(rx, db):
    sub = rx.device("a")
    pem, _ = await push.vapid_keys(db)
    payload = {"title": "Glyph", "body": "Needs you", "session_id": "s1", "tag": "t"}
    assert await push.send(_public(sub), payload, pem) == "ok"
    assert len(rx.got) == 1
    h = {k.lower(): v for k, v in rx.got[0]["headers"].items()}
    assert h["content-encoding"] == "aes128gcm"
    assert h["authorization"].lower().startswith("vapid ")
    assert "ttl" in h
    plain = http_ece.decrypt(rx.got[0]["body"], private_key=sub["_key"], auth_secret=sub["_auth"],
                             version="aes128gcm")
    assert json.loads(plain) == payload
    assert b"Needs you" not in rx.got[0]["body"]


async def test_a_gone_subscription_is_deleted_and_the_rest_still_get_theirs(rx, db):
    gone, live = rx.device("gone"), rx.device("live")
    rx.status["/push/gone"] = 410
    for s in (gone, live):
        await db.add_push_subscription(s["id"], s["endpoint"], s["p256dh"], s["auth"], "Test", s["origin_url"])
    out = await push.send_to_all(db, {"title": "Glyph", "body": "hi"})
    assert out == {"gone": "gone", "live": "ok"}
    assert [s["id"] for s in await db.list_push_subscriptions()] == ["live"]
    assert {g["path"] for g in rx.got} == {"/push/gone", "/push/live"}
    assert (await db.list_push_subscriptions())[0]["last_ok_at"]


async def test_a_failure_changes_nothing(rx, db):
    s = rx.device("flaky")
    rx.status["/push/flaky"] = 500
    await db.add_push_subscription(s["id"], s["endpoint"], s["p256dh"], s["auth"], "Test", s["origin_url"])
    assert await push.send(_public(s), {"title": "x"}, (await push.vapid_keys(db))[0]) == "failed"
    assert (await push.send_to_all(db, {"title": "x"})) == {"flaky": "failed"}
    assert len(await db.list_push_subscriptions()) == 1


async def test_an_unreachable_service_is_failed_not_raised(db):
    s = {"endpoint": "http://127.0.0.1:1/push/x", "p256dh": _b64(b"\x04" + os.urandom(64)),
         "auth": _b64(os.urandom(16)), "origin_url": ""}
    assert await push.send(s, {"title": "x"}, (await push.vapid_keys(db))[0]) == "failed"


async def test_the_vapid_pair_is_made_once(db):
    a = await push.vapid_keys(db)
    b = await push.vapid_keys(db)
    assert a == b
    assert a[0].startswith("-----BEGIN PRIVATE KEY-----")
    assert len(base64.urlsafe_b64decode(a[1] + "==")) == 65


async def test_payload_carries_nothing_but_the_allowed_fields(rx, db):
    s = rx.device("p")
    with pytest.raises(ValueError):
        await push.send(_public(s), {"title": "x", "secret": "leak"}, (await push.vapid_keys(db))[0])
    assert rx.got == []


@pytest.fixture(autouse=True)
def _local_receiver_is_http(monkeypatch):
    monkeypatch.setattr(push, "_ALLOW_INSECURE_ENDPOINTS", True)


@pytest.fixture
def client():
    with TestClient(server.app, client=("127.0.0.1", 50000)) as c:
        yield c


def _sub(endpoint: str, **extra) -> dict:
    return {"endpoint": endpoint, "keys": {"p256dh": "P", "auth": "A"}, "device": "x",
            "origin_url": "https://mac.tail1234.ts.net", **extra}


def test_subscribe_upserts_by_endpoint(client):
    ua = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)"}
    a = client.post("/api/push/subscribe", json=_sub("https://push.example/1"), headers=ua).json()
    b = client.post("/api/push/subscribe", json=_sub("https://push.example/1"), headers=ua).json()
    assert a["id"] == b["id"]
    rows = client.get("/api/push/subscriptions").json()
    mine = [r for r in rows if r["endpoint"] == "https://push.example/1"]
    assert len(mine) == 1 and mine[0]["device"] == "iPhone"
    assert mine[0]["prefs"] == {"needs_you": True, "finished": True, "failed": True}
    client.delete(f"/api/push/subscriptions/{a['id']}")


def test_patch_and_delete_a_subscription(client):
    sid = client.post("/api/push/subscribe", json=_sub("https://push.example/2")).json()["id"]
    r = client.patch(f"/api/push/subscriptions/{sid}", json={"device": "Mums", "prefs": {"finished": False}})
    assert r.status_code == 200
    row = next(x for x in client.get("/api/push/subscriptions").json() if x["id"] == sid)
    assert row["device"] == "Mums" and row["prefs"]["finished"] is False and row["prefs"]["needs_you"] is True
    assert client.delete(f"/api/push/subscriptions/{sid}").status_code == 200
    assert all(x["id"] != sid for x in client.get("/api/push/subscriptions").json())
    assert client.patch(f"/api/push/subscriptions/{sid}", json={"device": "x"}).status_code == 404


def test_the_public_key_is_served_and_neither_key_is_in_settings(client):
    key = client.get("/api/push/public-key").json()["key"]
    assert key == client.get("/api/push/public-key").json()["key"]
    private = client.portal.call(server.app.state.db.get_setting, "push.vapid_private")
    body = client.get("/api/settings").text
    assert key not in body and "BEGIN PRIVATE KEY" not in body
    assert private and private.splitlines()[1] not in body


def test_the_test_route_pushes_to_that_device(client, rx):
    s = rx.device("t")
    sid = client.post("/api/push/subscribe", json={
        "endpoint": s["endpoint"], "keys": {"p256dh": s["p256dh"], "auth": s["auth"]},
        "device": "t", "origin_url": s["origin_url"]}).json()["id"]
    r = client.post(f"/api/push/subscriptions/{sid}/test")
    assert r.status_code == 200 and r.json()["result"] == "ok"
    plain = http_ece.decrypt(rx.got[0]["body"], private_key=s["_key"], auth_secret=s["_auth"],
                             version="aes128gcm")
    assert json.loads(plain) == {"title": "Glyph", "body": "Test notification", "tag": "glyph-test",
                                 "url": "https://mac.tail1234.ts.net/"}
    client.delete(f"/api/push/subscriptions/{sid}")
    assert client.post("/api/push/subscriptions/nope/test").status_code == 404


def test_an_http_endpoint_or_origin_is_refused(client, monkeypatch):
    monkeypatch.setattr(push, "_ALLOW_INSECURE_ENDPOINTS", False)
    assert client.post("/api/push/subscribe", json=_sub("http://127.0.0.1:1/x")).status_code == 400
    assert client.post("/api/push/subscribe", json=_sub("https://push.example/3", origin_url="http://lan:8765")
                       ).status_code == 400
    r = client.post("/api/push/subscribe", json=_sub("https://push.example/3", origin_url=""))
    assert r.status_code == 200
    client.delete(f"/api/push/subscriptions/{r.json()['id']}")


async def test_an_http_origin_is_not_used_as_the_vapid_subject(rx, db):
    for origin, want in (("http://localhost:8765", "mailto:glyph@example.com"),
                         ("https://mac.tail1234.ts.net", "https://mac.tail1234.ts.net"), ("", "mailto:glyph@example.com")):
        rx.got.clear()
        s = _public(rx.device("o"))
        s["origin_url"] = origin
        assert await push.send(s, {"title": "x"}, (await push.vapid_keys(db))[0]) == "ok"
        tok = {k.lower(): v for k, v in rx.got[0]["headers"].items()}["authorization"].split("t=")[1].split(",")[0]
        claims = json.loads(base64.urlsafe_b64decode(tok.split(".")[1] + "=="))
        assert claims["sub"] == want


async def test_two_first_calls_end_on_one_pair(db):
    a, b = await asyncio.gather(push.vapid_keys(db), push.vapid_keys(db))
    assert a == b == await push.vapid_keys(db)


async def test_a_bad_payload_raises_from_the_fan_out_and_sends_nothing(rx, db):
    s = rx.device("z")
    await db.add_push_subscription(s["id"], s["endpoint"], s["p256dh"], s["auth"], "T", s["origin_url"])
    with pytest.raises(ValueError):
        await push.send_to_all(db, {"title": "x", "secret": "leak"})
    assert rx.got == []


async def test_a_slow_service_is_cut_off_at_the_total_bound(rx, db, monkeypatch):
    monkeypatch.setattr(push, "SEND_TIMEOUT", 0.2)
    slow, fast = rx.device("slow"), rx.device("fast")
    rx.delay["/push/slow"] = 3
    for s in (slow, fast):
        await db.add_push_subscription(s["id"], s["endpoint"], s["p256dh"], s["auth"], "T", s["origin_url"])
    t = time.monotonic()
    out = await push.send_to_all(db, {"title": "x"})
    assert out["fast"] == "ok" and out["slow"] == "failed"
    assert time.monotonic() - t < 2.8
    assert len(await db.list_push_subscriptions()) == 2
