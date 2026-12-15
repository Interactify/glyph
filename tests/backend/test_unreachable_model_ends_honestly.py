"""A run whose model server cannot be reached must not end reading `done`.

2026-10-02, session 8041184e ("plan P1"), a benchmark on a scratch Glyph whose process could not
reach http://llm-server.local:8080/v1. The person queued a message; the session ended `done` four seconds
later with NO assistant message, NO note and NO error row in its record. The only trace was an
inbox notification ("The model could not respond: Connection error.") — the session itself read as
a finished run that had simply said nothing.

Two faults, both in the run's tail, not in the client:
  * the loop does say it (a `run_error`), but `_persist` writes no row for that event, so the
    session's own record has nothing to show once the socket is gone;
  * `_finish_run` is called with `final_status="done"` on every non-plan run, whatever it said.

Reproduced through the REAL client — the openai SDK over an httpx transport that refuses the
connection — so the error is the exact one a blocked network produces. No network is touched.
"""
import json

import httpx
from openai import AsyncOpenAI

from glyph.agent.engine import Engine
from glyph.agent.llm import OllamaClient
from glyph.knowledge.store import KnowledgeStore
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool

URL = "http://llm-server.local:8080/v1"
REASON = "[Errno 8] nodename nor servname provided, or not known"


def _unreachable_client() -> OllamaClient:
    def refuse(request: httpx.Request):
        raise httpx.ConnectError(REASON, request=request)

    llm = OllamaClient(model="GLM-5.3-Flash", base_url=URL, api_key="x")
    # max_retries=0: the SDK's own backoff would only make the test slow, not different.
    llm._client = AsyncOpenAI(base_url=URL, api_key="x", max_retries=0,
                              http_client=httpx.AsyncClient(transport=httpx.MockTransport(refuse)))
    return llm


def _engine(db, tmp_path, llm, broadcasts):
    return Engine(db=db, llm_factory=lambda model=None: llm,
                  registry_factory=lambda store=None, disabled=None: ToolRegistry([ShellTool()]),
                  store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                  broadcast=broadcasts.append, reflect_enabled=lambda: False,
                  verify_enabled=lambda: False)


async def _run_once(db, tmp_path):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "plan P1")
    broadcasts: list = []
    engine = _engine(db, tmp_path, _unreachable_client(), broadcasts)
    engine.start()
    await engine.enqueue("s1", "p1", "Plan this as a task tree with task_write.")
    await engine.resume()
    await engine.queue_idle(timeout=60)      # raises if the run never finishes
    return broadcasts


async def test_an_unreachable_model_does_not_end_the_session_done(db, tmp_path):
    await _run_once(db, tmp_path)
    status = (await db.get_session("s1"))["status"]
    assert status == "error", f"a run that never reached its model ended {status!r}"


async def test_the_session_itself_says_the_model_server_could_not_be_reached(db, tmp_path):
    await _run_once(db, tmp_path)
    rows = await db.get_messages("s1")
    errors = [m["content"] for m in rows if m["role"] == "error"]
    assert errors, f"nothing in the session's own record says why: {[m['role'] for m in rows]}"
    assert any(f"Could not reach the model server at {URL}" in e for e in errors), errors
    assert any(REASON in e for e in errors), f"the reason the connection failed is lost: {errors}"
    # Said once: a model that cannot be reached is not asked again by the run's nudges.
    assert len(errors) == 1, errors
    assert not [m for m in rows if m["role"] == "assistant"], "an answer was faked"


async def test_the_error_row_reaches_the_timeline_and_never_the_models_history(db, tmp_path):
    await _run_once(db, tmp_path)
    timeline = await db.get_timeline("s1")
    assert any(it.get("role") == "error" for it in timeline if it["kind"] == "message")
    # The history the next run is built from is user/assistant rows only — an error row is for the
    # person, and must not be fed back to the model as something it said.
    hist_roles = {m["role"] for m in await db.get_messages("s1")
                  if m["role"] in ("user", "assistant")}
    assert "error" not in hist_roles


async def test_the_live_event_names_the_server_and_the_reason(db, tmp_path):
    broadcasts = await _run_once(db, tmp_path)
    errs = [b for b in broadcasts if b.get("type") == "run_error"]
    assert errs and all(f"Could not reach the model server at {URL}: " in e["message"] for e in errs)
    statuses = [b["status"] for b in broadcasts if b.get("type") == "session_status"]
    assert statuses[-1] == "error", statuses


async def test_a_plan_run_is_not_nudged_to_ask_the_unreachable_model_again(db, tmp_path):
    """A plan-task run that wrote no tree is nudged to write one (PLAN_NUDGE_MAX more runs). When
    the reason it wrote none is that its model could not be reached, every nudge fails the same way
    and the session says the same error again and again."""
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "plan P1")
    calls = {"n": 0}
    llm = _unreachable_client()
    real = llm._client.chat.completions.create

    async def counted(*a, **kw):
        calls["n"] += 1
        return await real(*a, **kw)

    llm._client.chat.completions.create = counted
    engine = _engine(db, tmp_path, llm, [])
    engine.start()
    await engine.enqueue("s1", "p1", "Plan this as a task tree with task_write.",
                         force_skill="plan-task")
    await engine.resume()
    await engine.queue_idle(timeout=60)
    errors = [m for m in await db.get_messages("s1") if m["role"] == "error"]
    assert len(errors) == 1, [m["content"] for m in errors]
    assert calls["n"] == 1, f"the unreachable model was asked {calls['n']} times"
    assert (await db.get_session("s1"))["status"] == "error"


def _wrapped(cls, cause):
    """An SDK error raised from a transport error, as the SDK raises it."""
    req = httpx.Request("POST", URL + "/chat/completions")
    try:
        try:
            raise cause
        except Exception as inner:
            raise cls(request=req) from inner
    except Exception as outer:
        return outer


def test_only_a_failed_connect_is_called_unreachable():
    import openai
    from glyph.agent.loop import MODEL_FAILED_PREFIX, model_failure_message
    llm = OllamaClient(model="m", base_url=URL, api_key="x")
    req = httpx.Request("POST", URL)

    refused = _wrapped(openai.APIConnectionError, httpx.ConnectError("Connection refused", request=req))
    assert model_failure_message(refused, llm) == (
        f"Could not reach the model server at {URL}: Connection refused")

    # It was reached, and then the connection broke: not "could not reach".
    dropped = _wrapped(openai.APIConnectionError, httpx.RemoteProtocolError(
        "Server disconnected without sending a response.", request=req))
    said = model_failure_message(dropped, llm)
    assert "Could not reach" not in said
    assert said.startswith(MODEL_FAILED_PREFIX) and URL in said and "Server disconnected" in said

    # A timeout is a timeout: a slow model is not a network to go and check. APITimeoutError
    # subclasses APIConnectionError, so it must be told apart before the connection wording.
    slow = _wrapped(openai.APITimeoutError, httpx.ReadTimeout("timed out", request=req))
    assert model_failure_message(slow, llm) == f"{MODEL_FAILED_PREFIX} Request timed out."
    # …wherever in the chain the timeout sits, and however the transport spelled it.
    connect_slow = _wrapped(openai.APIConnectionError, httpx.ConnectTimeout("timed out", request=req))
    assert model_failure_message(connect_slow, llm) == f"{MODEL_FAILED_PREFIX} Connection error."

    # Anything else keeps the wording it had, and a client with no address is not given one.
    assert model_failure_message(RuntimeError("boom"), object()) == f"{MODEL_FAILED_PREFIX} boom"
    assert model_failure_message(ConnectionRefusedError("refused"), object()) == (
        "Could not reach the model server: refused")


def test_an_exception_with_no_words_is_named_by_its_type():
    """Found live (delegation 61391b81, 2026-10-11): a sub-agent ended "The model could not respond: "
    and nothing after the colon. httpx's timeouts and a bare TimeoutError say nothing in `str()` —
    the type is then the only reason there is, and it is better than none."""
    from glyph.agent.loop import MODEL_FAILED_PREFIX, model_failure_message
    llm = OllamaClient(model="m", base_url=URL, api_key="x")
    req = httpx.Request("POST", URL)
    for exc, name in ((TimeoutError(), "TimeoutError"),
                      (httpx.ReadTimeout("", request=req), "ReadTimeout"),
                      (RuntimeError(), "RuntimeError"),
                      (ValueError("   "), "ValueError")):
        said = model_failure_message(exc, llm)
        assert said == f"{MODEL_FAILED_PREFIX} {name}", said
    # A wrapper with no words of its own says its cause's, as the connection wording already does.
    try:
        try:
            raise httpx.ReadTimeout("read timed out", request=req)
        except Exception as inner:
            raise TimeoutError() from inner
    except TimeoutError as outer:
        assert model_failure_message(outer, llm) == f"{MODEL_FAILED_PREFIX} read timed out"


# ── the inbox says what the session says ──────────────────────────────────────────────────────

class _SubAgentFailsLLM:
    """The orchestrator delegates; the sub-agent's model call fails; the orchestrator answers."""

    def __init__(self):
        self.calls = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        from glyph.agent.llm import AssistantTurn, ToolCall
        self.calls += 1
        # Told apart by who asks, not by order: the delegate returns at once (background, 9/10),
        # so the orchestrator's next turn can come before the sub-agent's first.
        first = next((m for m in messages if m.get("role") == "user"), {})
        if str(first.get("content", "")).strip() == "look something up":
            raise ConnectionRefusedError("refused")          # the sub-agent's only turn
        if self.calls == 1:
            return AssistantTurn(content="", tool_calls=[ToolCall("d1", "delegate", json.dumps(
                {"task": "look something up"}))])
        return AssistantTurn(content="Done without the lookup.", tool_calls=[])


async def test_a_sub_agents_failure_is_not_filed_as_the_run_failing(db, tmp_path):
    """The inbox took the FIRST run_error of any kind — a sub-agent's included — and filed "Run
    failed" for a run whose session reads `done`."""
    from glyph.builtin.tools import DelegateTool
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "with a helper")
    engine = Engine(db=db, llm_factory=lambda model=None: llm,
                    registry_factory=lambda store=None, disabled=None: ToolRegistry(
                        [t for t in (DelegateTool(), ShellTool()) if t.name not in (disabled or set())]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=lambda d: None, reflect_enabled=lambda: False,
                    verify_enabled=lambda: False)
    llm = _SubAgentFailsLLM()
    engine.start()
    await engine.enqueue("s1", "p1", "do it")
    await engine.resume()
    await engine.queue_idle(timeout=60)
    assert llm.calls >= 3, "the scenario did not run as built"
    assert (await db.get_session("s1"))["status"] == "done"
    assert [n for n in await db.list_notifications() if n["title"] == "Run failed"] == []


async def test_the_inbox_files_the_runs_own_failure_once_in_its_words(db, tmp_path):
    await _run_once(db, tmp_path)
    failed = [n for n in await db.list_notifications() if n["title"] == "Run failed"]
    assert [n["body"] for n in failed] == [
        f"Could not reach the model server at {URL}: {REASON}"]
