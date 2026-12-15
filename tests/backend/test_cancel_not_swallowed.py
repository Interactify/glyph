"""A cancel that arrives the moment the awaited work finishes must still land.

On Python 3.11 `asyncio.wait_for` loses it (CPython gh-86296, fixed in 3.12): when the outer task is
cancelled in the same loop turn as the inner awaitable completes, `wait_for` sees `fut.done()` in its
`except CancelledError` and RETURNS the result. The caller carries on as if nobody had asked it to
stop. A harness on feat/parallel lost a Stop that way — 4 of 14 heavy runs hung; after moving to
`asyncio.timeout`, 10 of 10 passed.

`async with asyncio.timeout(...)` does not have the hole: the task awaits the inner work itself, and
`Task.cancel()` on a task whose awaited future is already done sets `_must_cancel`, so the next step
throws `CancelledError` in regardless.

The race is made deterministic here, not sampled: the inner awaitable parks on a future the test
owns, and the test resolves that future and cancels the caller in ONE synchronous block — nothing
runs in between, so every run is the losing interleaving.
"""
from __future__ import annotations

import ast
import asyncio
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

import glyph


class _Gate:
    """The inner awaitable: says when it is parked, then waits for the test to release it."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.fut: asyncio.Future = asyncio.get_running_loop().create_future()

    async def park(self):
        self.entered.set()
        return await self.fut


async def _cancel_as_inner_completes(call, gate: _Gate, value) -> asyncio.Task:
    """Start `call()`, wait until its inner awaitable is parked on `gate`, then — with no await in
    between — complete the inner work AND cancel the caller. Returns the finished task."""
    task = asyncio.create_task(call())
    await asyncio.wait_for(gate.entered.wait(), 5)     # the test's own wait, not the code under test
    assert not task.done()
    gate.fut.set_result(value)
    assert task.cancel()
    await asyncio.wait({task}, timeout=5)
    assert task.done(), "the caller never finished after the cancel"
    return task


def _assert_cancel_landed(task: asyncio.Task) -> None:
    if not task.cancelled():
        exc = task.exception()
        got = f"raised {exc!r}" if exc is not None else f"returned {task.result()!r}"
        pytest.fail(f"the cancel was swallowed: the caller {got} instead of being cancelled")


# ---- the harness can see the bug --------------------------------------------------------------

@pytest.mark.skipif(sys.version_info >= (3, 12), reason="gh-86296 is fixed in 3.12")
async def test_precondition_wait_for_swallows_this_exact_interleaving():
    """Without this, a green run below could mean the harness never produced the race."""
    gate = _Gate()

    async def old_style():
        return await asyncio.wait_for(gate.park(), 30)

    task = await _cancel_as_inner_completes(old_style, gate, "done")
    assert not task.cancelled() and task.result() == "done"


async def test_timeout_block_delivers_this_exact_interleaving():
    gate = _Gate()

    async def new_style():
        async with asyncio.timeout(30):
            return await gate.park()

    _assert_cancel_landed(await _cancel_as_inner_completes(new_style, gate, "done"))


# ---- model calls --------------------------------------------------------------------------------

class _ParkedLLM:
    def __init__(self, gate: _Gate) -> None:
        self.gate = gate

    def complete(self, *_a, **_k):
        return self.gate.park()


def _turn(content: str = "x"):
    return SimpleNamespace(content=content, usage=None, reasoning="", tool_calls=[])


async def test_classify_ending_model_call():
    from glyph.agent import ending
    gate = _Gate()
    task = await _cancel_as_inner_completes(
        lambda: ending.classify_ending(_ParkedLLM(gate), "all done", timeout=30), gate, _turn("{}"))
    _assert_cancel_landed(task)


async def test_route_prompt_model_call():
    from glyph.agent import router
    gate = _Gate()
    task = await _cancel_as_inner_completes(
        lambda: router.route_prompt("t", [{"name": "code"}], _ParkedLLM(gate)), gate, _turn("code"))
    _assert_cancel_landed(task)


async def test_extract_requirements_model_call():
    from glyph.agent import requirements_extract
    gate = _Gate()
    task = await _cancel_as_inner_completes(
        lambda: requirements_extract.extract_requirements(_ParkedLLM(gate), ["build a game"], timeout=30),
        gate, _turn('{"requirements": []}'))
    _assert_cancel_landed(task)


async def test_research_orchestration_model_call():
    from glyph.agent import research
    gate = _Gate()
    task = await _cancel_as_inner_completes(
        lambda: research._ask_one(_ParkedLLM(gate), "sys", "user", timeout=30), gate, _turn("answer"))
    _assert_cancel_landed(task)


# ---- a run waiting on a person ------------------------------------------------------------------

async def test_bounded_approval_wait():
    from glyph.agent.approval import ApprovalManager
    mgr = ApprovalManager()
    entered = asyncio.Event()
    task = asyncio.create_task(mgr.request("a1", timeout=30))

    async def parked():
        while "a1" not in mgr._pending:
            await asyncio.sleep(0)
        entered.set()
    await asyncio.wait_for(parked(), 5)
    await asyncio.sleep(0)                          # request() is now suspended on the future
    mgr.resolve("a1", True)                         # the person answers …
    assert task.cancel()                            # … in the same turn as the Stop
    await asyncio.wait({task}, timeout=5)
    _assert_cancel_landed(task)


# ---- tool calls ----------------------------------------------------------------------------------

async def test_mcp_call_tool():
    from mcp.server.fastmcp import FastMCP
    from glyph.mcp.manager import McpManager

    srv = FastMCP("echo")

    @srv.tool()
    def shout(text: str) -> str:
        return text.upper()

    mgr = McpManager.in_memory({"echo": srv})
    await mgr.connect_all()
    conn = mgr._conns["echo"]
    real = conn.session
    gate = _Gate()
    conn.session = SimpleNamespace(call_tool=lambda *_a, **_k: gate.park())
    try:
        task = await _cancel_as_inner_completes(
            lambda: mgr.call_tool("echo", "shout", {"text": "hi"}), gate,
            SimpleNamespace(content=[], isError=False, structuredContent=None))
        _assert_cancel_landed(task)
    finally:
        conn.session = real
        await mgr.shutdown()


async def test_reapable_launch_is_reaped_when_cancelled_as_it_lands():
    """The swallow here is worse than a lost Stop: the caller gets a browser it was told to drop.

    The launch is handed over as a bare future, not `gate.park()`: under `shield` a coroutine adds
    one more callback hop before the shielded future is done, and that hop closes the race. A bare
    future is the interleaving that loses."""
    from glyph.tools.reap import reapable
    gate = _Gate()
    shut_down: list = []

    async def shut(obj):
        shut_down.append(obj)

    async def call():
        gate.entered.set()                  # no await between this and reapable parking
        return await reapable(gate.fut, shut, 30)

    task = await _cancel_as_inner_completes(call, gate, "browser")
    _assert_cancel_landed(task)
    for _ in range(5):
        await asyncio.sleep(0)
    assert shut_down == ["browser"]


# ---- git / subprocess helpers the run and its tools call ------------------------------------------

class _ParkedProc:
    def __init__(self, gate: _Gate) -> None:
        self.gate = gate
        self.returncode = None
        self.pid = None             # never a real pid: nothing here may signal a process group

    async def communicate(self, *_a, **_k):
        out = await self.gate.park()
        self.returncode = 0
        return out

    async def wait(self):
        self.returncode = self.returncode if self.returncode is not None else -9
        return self.returncode

    def kill(self):
        self.returncode = -9

    def terminate(self):
        self.returncode = -15


@pytest.fixture
def parked_proc(monkeypatch):
    gate_box: dict = {}

    async def fake_exec(*_a, **_k):
        return _ParkedProc(gate_box["gate"])

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    def arm() -> _Gate:
        gate_box["gate"] = _Gate()
        return gate_box["gate"]
    return arm


async def test_engine_git(parked_proc, tmp_path):
    from glyph.agent.engine import Engine
    gate = parked_proc()
    task = await _cancel_as_inner_completes(
        lambda: Engine._git(object(), str(tmp_path), "status"), gate, (b"", b""))
    _assert_cancel_landed(task)


async def test_dev_env_git(parked_proc, tmp_path):
    from glyph.agent import dev_env
    gate = parked_proc()
    task = await _cancel_as_inner_completes(lambda: dev_env._git(str(tmp_path), "status"), gate, (b"", None))
    _assert_cancel_landed(task)


async def test_github_runner(parked_proc, tmp_path):
    from glyph.github import manager
    gate = parked_proc()
    task = await _cancel_as_inner_completes(
        lambda: manager._default_runner("git", ["status"], str(tmp_path), None), gate, (b"", b""))
    _assert_cancel_landed(task)


async def test_search_container_docker(parked_proc):
    from glyph.search import container
    gate = parked_proc()
    task = await _cancel_as_inner_completes(lambda: container._docker(["docker", "ps"], 30), gate, (b"", None))
    _assert_cancel_landed(task)


# ---- nothing on a cancellable path goes back to wait_for ------------------------------------------

# Every `asyncio.wait_for` still in glyph/, by (file, enclosing function), and why it may stay.
# The rest were moved to `asyncio.timeout`. A new `wait_for` fails this test until it is either
# moved too or listed here with its reason.
_ALLOWED = Counter({
    # Settings/HTTP model probes: only a client disconnect cancels them, and a probe finishing its
    # ≤15 s listing after that harms nothing. No run, sub-agent, queue or model call goes through them.
    ("server.py", "_listing"): 1,
    ("server.py", "_models_response"): 1,
    ("server.py", "model_server_models"): 1,
    ("server.py", "probe"): 1,
    ("server.py", "model_status"): 2,
    # Runs in a task of its own that nobody cancels; callers await it through `asyncio.shield`.
    ("model_servers.py", "_load"): 1,
    # MCP connect/close: server lifecycle (startup, Settings, reconnect), not a run's tool call.
    ("mcp/manager.py", "_connect_one"): 1,
    ("mcp/manager.py", "_close"): 1,
    # The OAuth callback wait belongs to an HTTP flow in the browser, not to a run.
    ("mcp/oauth.py", "handler"): 1,
    # Image server shutdown and the image setup job: Settings and lifecycle, not a run.
    # Already inside `except BaseException: … raise` — the cancel being handled is re-raised after
    # it, and a second one is caught by the same `except BaseException`. wait_for changes nothing.
    ("agent/dev_env.py", "run_on_baseline"): 1,
})


def _wait_for_sites() -> Counter:
    root = Path(glyph.__file__).parent
    found: Counter = Counter()
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        stack: list[str] = []

        class V(ast.NodeVisitor):
            def _fn(self, node):
                stack.append(node.name)
                self.generic_visit(node)
                stack.pop()
            visit_FunctionDef = visit_AsyncFunctionDef = _fn

            def visit_Call(self, node):
                f = node.func
                if (isinstance(f, ast.Attribute) and f.attr == "wait_for"
                        and isinstance(f.value, ast.Name) and f.value.id == "asyncio"):
                    found[(path.relative_to(root).as_posix(), stack[-1] if stack else "<module>")] += 1
                self.generic_visit(node)
        V().visit(tree)
    return found


def test_every_remaining_wait_for_is_one_a_cancel_cannot_be_lost_in():
    found = _wait_for_sites()
    unexpected = found - _ALLOWED
    stale = _ALLOWED - found
    assert not unexpected, (
        f"asyncio.wait_for on a path a cancel may need to reach: {dict(unexpected)} — on 3.11 it "
        f"swallows a cancel that lands as the work completes (gh-86296). Use `async with "
        f"asyncio.timeout(...)`, or list it in _ALLOWED with the reason it cannot matter.")
    assert not stale, f"_ALLOWED lists sites that no longer exist: {dict(stale)}"
