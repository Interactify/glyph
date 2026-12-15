"""What reaches the phone, when, and when not: the gate, the payload, the engine's end-of-run call,
the needs-you hook, and the presence route. The push service is a real local receiver."""
import asyncio
import json
import tempfile
import unittest.mock
from pathlib import Path

import http_ece
import pytest
from fastapi.testclient import TestClient

import glyph.agent.engine as engine_mod
from glyph import server
from glyph.agent.engine import Engine
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.phone import push
from glyph.phone.push import PushGate, payload_for
from glyph.tools.base import ToolRegistry
from tests.backend.test_push_send import Receiver, rx  # noqa: F401  (rx is a fixture)


def test_presence_suppresses_then_expires():
    t = [1000.0]; g = PushGate(clock=lambda: t[0])
    g.seen("s1")
    assert g.allow("s1", "finished") is False
    assert g.allow("s2", "finished") is True
    t[0] += 61
    assert g.allow("s1", "finished") is True


def test_a_burst_of_prompts_is_one_push():
    t = [0.0]; g = PushGate(clock=lambda: t[0])
    assert g.allow("s1", "needs_you") is True
    t[0] += 3
    assert g.allow("s1", "needs_you") is False
    t[0] += 8
    assert g.allow("s1", "needs_you") is True
    assert g.allow("s1", "finished") is True          # a finish is never coalesced away


def test_the_payload_names_kinds_never_contents():
    p = payload_for("needs_you", "Shop", "Fix checkout", "s1", "p1", "https://m.ts.net",
                    prompt_kind="approval_requested")
    assert p["title"] == "Shop"
    assert p["body"] == "Needs your approval — Fix checkout"
    assert p["url"] == "https://m.ts.net/?project=p1&session=s1"
    assert p["tag"] == "s1"
    assert set(p) <= push.ALLOWED


@pytest.mark.parametrize("kind,prompt,body", [
    ("needs_you", "app_access_requested", "Needs your approval — T"),
    ("needs_you", "clarify_requested", "Has a question — T"),
    ("needs_you", "password_requested", "Needs a password — T"),
    ("needs_you", "blocked_task", "Is blocked — T"),
    ("needs_you", "verify_escalation", "Needs your judgement — T"),
    ("needs_you", "branch_conflict", "Has a branch conflict — T"),
    ("needs_you", "something_new", "Needs you — T"),
    ("finished", "", "Done — T"),
    ("failed", "", "Stopped with an error — T"),
])
def test_body_texts(kind, prompt, body):
    assert payload_for(kind, "P", "T", "s", "p", "", prompt)["body"] == body


# ---- the engine ---------------------------------------------------------------------------

async def _engine(tmp_path, db, seen):
    e = Engine(db=db, llm_factory=lambda m=None: object(),
               registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
               store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / f"p_{pid}")),
               broadcast=seen.append)
    e.on_run_end = server._push_on_run_end
    return e


@pytest.fixture
def pushes(monkeypatch):
    got: list[tuple] = []

    async def rec(kind, session_id, project_id, prompt_kind=""):
        got.append((kind, session_id, project_id, prompt_kind))
    monkeypatch.setattr(server, "_push_all", rec)
    return got


async def _run(run_task, pushes_wanted_after=None):
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db = await Database.connect(str(tmp / "t.db"))
        try:
            await db.create_project("p1", "P")
            await db.create_session("s1", "p1", "S")
            with unittest.mock.patch.object(engine_mod, "run_task", run_task):
                e = await _engine(tmp, db, [])
                e.start()
                await e.enqueue("s1", "p1", "go")
                await e.resume(); await e.queue_idle()
                await asyncio.gather(*list(e._run_end_tasks))
            return e
        finally:
            await db.close()


async def _answers(task, llm, registry, store, emit, **kw):
    emit(engine_mod.ev.AssistantMessageComplete(content="done"))
    return [{"role": "user", "content": task}, {"role": "assistant", "content": "done"}]


async def test_a_finished_run_pushes_once(pushes):
    await _run(_answers)
    assert pushes == [("finished", "s1", "p1", "")]


async def test_a_failed_run_pushes_failed(pushes):
    async def boom(*a, **kw):
        raise RuntimeError("the model broke")
    await _run(boom)
    assert pushes == [("failed", "s1", "p1", "")]


async def test_a_stopped_run_pushes_nothing(pushes):
    holder = {}

    async def stopped(task, llm, registry, store, emit, **kw):
        holder["e"].request_stop("s1")          # the person pressed Stop mid-run
        emit(engine_mod.ev.AssistantMessageComplete(content="Stopped"))
        emit(engine_mod.ev.RunFinished(delegation_id=""))
        return [{"role": "user", "content": task}]

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db = await Database.connect(str(tmp / "t.db"))
        try:
            await db.create_project("p1", "P")
            await db.create_session("s1", "p1", "S")
            with unittest.mock.patch.object(engine_mod, "run_task", stopped):
                e = await _engine(tmp, db, [])
                holder["e"] = e
                e.start()
                await e.enqueue("s1", "p1", "go")
                await e.resume(); await e.queue_idle()
                await asyncio.gather(*list(e._run_end_tasks))
        finally:
            await db.close()
    assert pushes == []


async def test_a_run_ending_with_a_card_standing_does_not_say_done(db, pushes, monkeypatch):
    monkeypatch.setattr(server.hub, "broadcast", lambda d: None)
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    monkeypatch.setattr(server, "_NEEDS_YOU_SENT", {})
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    server.approvals.note_prompt({"id": "b1", "type": "branch_conflict", "session_id": "s1"})
    try:
        await asyncio.gather(*list(server._NEEDS_YOU_TASKS))
        await server._push_on_run_end("s1", "p1", "done")
        await server._push_on_run_end("s1", "p1", "error")
        assert [p[0] for p in pushes] == ["needs_you", "failed"]
    finally:
        server.approvals.resolve("b1", None)
        await asyncio.gather(*list(server._NEEDS_YOU_TASKS))


async def test_a_run_that_raises_after_stop_pushes_nothing(pushes):
    holder = {}

    async def stop_then_crash(*a, **kw):
        holder["e"].request_stop("s1")          # Stop pressed; the run then dies with an error
        raise RuntimeError("died while stopping")

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db = await Database.connect(str(tmp / "t.db"))
        try:
            await db.create_project("p1", "P")
            await db.create_session("s1", "p1", "S")
            with unittest.mock.patch.object(engine_mod, "run_task", stop_then_crash):
                e = await _engine(tmp, db, [])
                holder["e"] = e
                e.start()
                await e.enqueue("s1", "p1", "go")
                await e.resume(); await e.queue_idle()
                await asyncio.gather(*list(e._run_end_tasks))
        finally:
            await db.close()
    assert pushes == []


async def test_a_prompt_lookup_that_raises_still_sends_the_push(db, pushes, monkeypatch):
    monkeypatch.setattr(server.hub, "broadcast", lambda d: None)
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    monkeypatch.setattr(server, "_NEEDS_YOU_SENT", {})

    async def boom(sid):
        raise RuntimeError("prompt store unavailable")
    monkeypatch.setattr(server, "_pending_prompts", boom)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    server.approvals.note_prompt({"id": "a1", "type": "approval_requested", "session_id": "s1"})
    try:
        await asyncio.gather(*list(server._NEEDS_YOU_TASKS))
        assert pushes == [("needs_you", "s1", "p1", "")]
    finally:
        server.approvals.resolve("a1", None)
        await asyncio.gather(*list(server._NEEDS_YOU_TASKS))


def test_a_hidden_tab_stops_suppressing():
    t = [0.0]; g = PushGate(clock=lambda: t[0])
    g.seen("s1"); g.unseen("s1")
    assert g.allow("s1", "finished") is True


async def test_a_sub_agent_finishing_pushes_nothing(pushes):
    async def with_sub(task, llm, registry, store, emit, **kw):
        emit(engine_mod.ev.DelegationComplete(id="d1", ok=True))
        emit(engine_mod.ev.RunFinished(delegation_id="d1"))
        emit(engine_mod.ev.AssistantMessageComplete(content="done"))
        return [{"role": "user", "content": task}, {"role": "assistant", "content": "done"}]
    await _run(with_sub)
    assert pushes == [("finished", "s1", "p1", "")]


async def test_a_push_that_raises_does_not_fail_the_run(monkeypatch):
    async def boom(*a):
        raise RuntimeError("push exploded")
    monkeypatch.setattr(server, "_push_on_run_end", boom)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db = await Database.connect(str(tmp / "t.db"))
        try:
            await db.create_project("p1", "P")
            await db.create_session("s1", "p1", "S")
            with unittest.mock.patch.object(engine_mod, "run_task", _answers):
                e = await _engine(tmp, db, [])
                e.on_run_end = boom
                e.start()
                await e.enqueue("s1", "p1", "go")
                await e.resume(); await e.queue_idle()
                await asyncio.gather(*list(e._run_end_tasks))
            assert (await db.get_session("s1"))["status"] == "done"
        finally:
            await db.close()


# ---- the needs-you hook -------------------------------------------------------------------

async def test_a_new_prompt_pushes_needs_you(db, pushes, monkeypatch):
    monkeypatch.setattr(server.hub, "broadcast", lambda d: None)
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    monkeypatch.setattr(server, "_NEEDS_YOU_SENT", {})
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "one")
    server.approvals.note_prompt({"id": "c1", "type": "clarify_requested", "session_id": "s1",
                                  "question": "secret question text"})
    await asyncio.gather(*list(server._NEEDS_YOU_TASKS))
    assert pushes == [("needs_you", "s1", "p1", "clarify_requested")]
    # answering it is not news
    server.approvals.resolve("c1", None)
    await asyncio.gather(*list(server._NEEDS_YOU_TASKS))
    assert len(pushes) == 1


# ---- delivery ----------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _local_receiver_is_http(monkeypatch):
    monkeypatch.setattr(push, "_ALLOW_INSECURE_ENDPOINTS", True)


async def _device(rx, db, name, prefs=None, origin="https://mac.tail1234.ts.net"):
    s = rx.device(name)
    s["origin_url"] = origin
    await db.add_push_subscription(s["id"], s["endpoint"], s["p256dh"], s["auth"], name, origin)
    if prefs:
        await db.update_push_subscription(s["id"], prefs=prefs)
    return s


async def test_no_devices_no_work(db, monkeypatch):
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    monkeypatch.setattr(server, "_push_gate", PushGate())
    sent = []

    async def spy(*a, **kw):
        sent.append(a)
        return "ok"
    monkeypatch.setattr(push, "send", spy)
    await server._push_all("finished", "s1", "p1")
    assert sent == []


async def test_a_device_that_opted_out_of_a_kind_gets_none(db, rx, monkeypatch):
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    monkeypatch.setattr(server, "_push_gate", PushGate())
    await db.create_project("p1", "Shop")
    await db.create_session("s1", "p1", "Fix checkout")
    await _device(rx, db, "quiet", prefs={"finished": False})
    d2 = await _device(rx, db, "loud", origin="https://other.ts.net")
    await server._push_all("finished", "s1", "p1")
    assert [g["path"] for g in rx.got] == ["/push/loud"]
    plain = http_ece.decrypt(rx.got[0]["body"], private_key=d2["_key"], auth_secret=d2["_auth"],
                             version="aes128gcm")
    p = json.loads(plain)
    assert p["body"] == "Done — Fix checkout" and p["title"] == "Shop"
    assert p["url"] == "https://other.ts.net/?project=p1&session=s1"      # that device's own origin
    h = {k.lower(): v for k, v in rx.got[0]["headers"].items()}
    assert h["urgency"] == "normal"


async def test_needs_you_goes_out_urgent(db, rx, monkeypatch):
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    monkeypatch.setattr(server, "_push_gate", PushGate())
    await db.create_project("p1", "Shop")
    await db.create_session("s1", "p1", "T")
    await _device(rx, db, "a")
    await server._push_all("needs_you", "s1", "p1", prompt_kind="clarify_requested")
    assert {k.lower(): v for k, v in rx.got[0]["headers"].items()}["urgency"] == "high"


@pytest.fixture
def client():
    with TestClient(server.app, client=("127.0.0.1", 50000)) as c:
        yield c


def test_presence_endpoint_feeds_the_gate(client, rx, monkeypatch):
    monkeypatch.setattr(server, "_push_gate", PushGate())
    db = server.app.state.db
    s = rx.device("pres")
    sid = client.post("/api/push/subscribe", json={
        "endpoint": s["endpoint"], "keys": {"p256dh": s["p256dh"], "auth": s["auth"]},
        "device": "t", "origin_url": s["origin_url"]}).json()["id"]
    try:
        assert client.post("/api/presence", json={"session_id": "s1", "visible": True}).json() == {}
        client.portal.call(server._push_all, "finished", "s1", "p1")
        assert rx.got == []
        client.portal.call(server._push_all, "finished", "s2", "p1")
        assert len(rx.got) == 1
        # a tab that hid says so, and is not counted as looking
        client.post("/api/presence", json={"session_id": "s3", "visible": False})
        client.portal.call(server._push_all, "finished", "s3", "p1")
        assert len(rx.got) == 2
    finally:
        client.delete(f"/api/push/subscriptions/{sid}")


def test_a_locked_phone_lets_the_push_through(client, rx, monkeypatch):
    monkeypatch.setattr(server, "_push_gate", PushGate())
    s = rx.device("lock")
    sid = client.post("/api/push/subscribe", json={
        "endpoint": s["endpoint"], "keys": {"p256dh": s["p256dh"], "auth": s["auth"]},
        "device": "t", "origin_url": s["origin_url"]}).json()["id"]
    try:
        client.post("/api/presence", json={"session_id": "s1", "visible": True})
        client.post("/api/presence", json={"session_id": "s1", "visible": False})
        client.portal.call(server._push_all, "finished", "s1", "p1")
        assert len(rx.got) == 1
    finally:
        client.delete(f"/api/push/subscriptions/{sid}")


async def test_an_empty_project_id_is_resolved_from_the_session(db, rx, monkeypatch):
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    monkeypatch.setattr(server, "_push_gate", PushGate())
    await db.create_project("p9", "Shop")
    await db.create_session("s1", "p9", "T")
    d = await _device(rx, db, "a")
    await server._push_all("finished", "s1", "")
    p = json.loads(http_ece.decrypt(rx.got[0]["body"], private_key=d["_key"], auth_secret=d["_auth"],
                                    version="aes128gcm"))
    assert p["project_id"] == "p9" and p["url"].endswith("?project=p9&session=s1")
