"""Web Push, sent from this machine.

Delivery goes through the browser vendor's push service (Apple for Safari, Google for Chrome) —
the only way to reach a locked phone. The payload is encrypted end to end (RFC 8291), and it is
still kept to what a lock screen may show: which project, which session, what kind of event."""
from __future__ import annotations

import asyncio
import base64
import json
import time
import traceback
from collections.abc import Callable

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

ALLOWED = frozenset({"title", "body", "project_id", "session_id", "url", "tag"})
SEND_TIMEOUT = 10.0
PRESENCE_WINDOW = 60.0      # a session seen this recently has a person looking at it
COALESCE_WINDOW = 10.0      # one session's prompts raised in a burst are one buzz, not five
# Test hook only (never a setting or env var): the tests' push service is a plain-http local socket.
_ALLOW_INSECURE_ENDPOINTS = False


async def vapid_keys(db) -> tuple[str, str]:
    """(private PEM, public base64url), made once. They are settings rows that are NOT in
    LLM_SETTINGS, so nothing that serves settings can see them."""
    priv = await db.get_setting("push.vapid_private")
    pub = await db.get_setting("push.vapid_public")
    if priv and pub:
        return priv, pub
    key = ec.generate_private_key(ec.SECP256R1())
    mine = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()
    # Two first calls racing must end on ONE pair, or a device subscribed with the loser's public key
    # fails forever. The first private key written wins; the public key is derived from what is stored.
    await db.conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('push.vapid_private', ?)",
                          (mine,))
    await db.conn.commit()
    priv = await db.get_setting("push.vapid_private")
    stored = serialization.load_pem_private_key(priv.encode(), None)
    point = stored.public_key().public_bytes(serialization.Encoding.X962,
                                             serialization.PublicFormat.UncompressedPoint)
    pub = base64.urlsafe_b64encode(point).rstrip(b"=").decode()
    await db.set_setting("push.vapid_public", pub)
    return priv, pub


def _post(sub: dict, payload: dict, private_pem: str, urgency: str = "normal") -> str:
    from py_vapid import Vapid
    from pywebpush import WebPushException, webpush
    # pywebpush's string form takes a file path or a raw/DER key, not PEM text — hence the object.
    vapid = Vapid.from_pem(private_pem.encode())
    # Apple rejects a `sub` that is neither https nor mailto; the subscriber's own origin is https.
    # An http origin (the Mac's own http://localhost, a LAN address) would make Apple answer 403
    # BadJwtToken on every push, so only an https one is used.
    origin = sub.get("origin_url") or ""
    # py_vapid refuses a mailto whose domain has no dot, so ".invalid" alone made every such push fail.
    claims = {"sub": origin if origin.startswith("https://") else "mailto:glyph@example.com"}
    try:
        webpush(subscription_info={"endpoint": sub["endpoint"],
                                   "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}},
                data=json.dumps(payload), vapid_private_key=vapid, vapid_claims=claims,
                ttl=3600, timeout=SEND_TIMEOUT, headers={"Urgency": urgency})
    except WebPushException as e:
        if e.status_code in (404, 410):
            return "gone"
        traceback.print_exc()
        return "failed"
    except Exception:
        traceback.print_exc()
        return "failed"
    return "ok"


async def send(sub: dict, payload: dict, private_pem: str, urgency: str = "normal") -> str:
    """One push to one device: "ok", "gone" (the service says it is dead for good) or "failed".
    `urgency` is the Web Push header: Apple and FCM only wake a sleeping phone for "high"."""
    if (extra := set(payload) - ALLOWED):
        raise ValueError(f"push payload may not carry {sorted(extra)}")
    return await asyncio.to_thread(_post, sub, payload, private_pem, urgency)


async def _bounded(sub: dict, payload: dict, pem: str, urgency: str = "normal") -> str:
    # requests' timeout is per read, not total: a service that trickles bytes would hold the fan-out.
    try:
        async with asyncio.timeout(SEND_TIMEOUT + 2):
            return await send(sub, payload, pem, urgency)
    except TimeoutError:
        return "failed"


async def _deliver(db, jobs: list[tuple[dict, dict]], urgency: str) -> dict[str, str]:
    """(subscription, payload) pairs, concurrently; one dead or slow device never holds back the
    rest. A dead one is deleted, a delivered one is stamped. Returns id -> result."""
    if not jobs:
        return {}
    for _, payload in jobs:
        if (extra := set(payload) - ALLOWED):
            raise ValueError(f"push payload may not carry {sorted(extra)}")   # a bug, not a device failure
    pem, _ = await vapid_keys(db)
    results = await asyncio.gather(*(_bounded(s, p, pem, urgency) for s, p in jobs),
                                   return_exceptions=True)
    out: dict[str, str] = {}
    for (s, _), r in zip(jobs, results):
        if not isinstance(r, str):
            traceback.print_exception(r)
            r = "failed"
        out[s["id"]] = r
        if r == "gone":
            await db.delete_push_subscription(s["id"])
        elif r == "ok":
            await db.touch_push_subscription(s["id"])
    return out


async def send_to_all(db, payload: dict) -> dict[str, str]:
    return await _deliver(db, [(s, payload) for s in await db.list_push_subscriptions()], "normal")


async def fan_out(db, kind: str, build_payload: Callable[[dict], dict],
                  urgency: str = "normal") -> dict[str, str]:
    """`kind` to every device that has not opted out of it, each with the payload built for IT (its
    own origin in the url). Returns id -> result."""
    subs = [s for s in await db.list_push_subscriptions() if (s.get("prefs") or {}).get(kind, True)]
    return await _deliver(db, [(s, build_payload(s)) for s in subs], urgency)


class PushGate:
    """When a push is NOT worth sending. In memory on purpose: a restart forgetting it costs at most
    one extra buzz."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._seen: dict[str, float] = {}
        self._needs_you: dict[str, float] = {}

    def seen(self, session_id: str) -> None:
        self._seen[session_id] = self._clock()

    def unseen(self, session_id: str) -> None:
        """The tab hid (a locked phone): its stamp must not keep suppressing for the rest of the
        window. Another visible client re-reports within seconds."""
        self._seen.pop(session_id, None)

    def allow(self, session_id: str, kind: str) -> bool:
        now = self._clock()
        if now - self._seen.get(session_id, -PRESENCE_WINDOW - 1) < PRESENCE_WINDOW:
            return False
        if kind == "needs_you":
            if now - self._needs_you.get(session_id, -COALESCE_WINDOW - 1) < COALESCE_WINDOW:
                return False
            self._needs_you[session_id] = now
        return True


_NEEDS = {
    "approval_requested": "Needs your approval", "app_access_requested": "Needs your approval",
    "clarify_requested": "Has a question", "password_requested": "Needs a password",
    "blocked_task": "Is blocked", "verify_escalation": "Needs your judgement",
    "branch_conflict": "Has a branch conflict",
    # Not prompts: a run that ended needing the person with no card to say so (C1, C2).
    "stuck": "Is stuck", "plan_review": "Plan ready for review",
}


def payload_for(kind: str, project_name: str, session_title: str, session_id: str, project_id: str,
                origin_url: str, prompt_kind: str = "") -> dict:
    """What a lock screen may show: the project, a sentence naming the KIND of event and the session's
    title. Never the prompt's text, a command or a file — those stay on this machine."""
    if kind == "needs_you":
        lead = _NEEDS.get(prompt_kind, "Needs you")
    else:
        lead = {"finished": "Done", "failed": "Stopped with an error"}[kind]
    return {"title": project_name, "body": f"{lead} — {session_title}", "project_id": project_id,
            "session_id": session_id, "tag": session_id,
            "url": f"{origin_url}/?project={project_id}&session={session_id}"}
