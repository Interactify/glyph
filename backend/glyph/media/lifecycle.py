"""Media's lifespan work: the gate learns which servers are exclusive, and keeps learning it.

The gate asks `discovery.exclusive_for` on every chat call, and that reads the cache only. So the
cache must be filled before the first video (or a chat call already running on a mixed server would
overlap the render), and re-read while video is on: a chat model's own `concurrent_with_video` turns
true once it fits beside the video model, and then the gate must let go of that model by itself. A settings save
(the switch, the model servers) wakes the watcher at once (`nudge`); edits through
/api/model-servers are seen at the next tick, because the server list's own version changes.

The watcher runs only while video or images are on (`follow`, at boot and after every settings
save): both are off by default, and a 2 s tick for a feature nobody turned on is waste. One read of a
server's /v1/models serves every kind.
"""
from __future__ import annotations

import asyncio
import time
from contextlib import suppress
from typing import Callable, Optional

from glyph import model_servers
from glyph.media import discovery, gate

#: How often the watcher re-reads every server while video is on — discovery's own cache life.
REFRESH_S = discovery.TTL
#: How often it looks, without any network, whether the switch or the server list changed.
TICK_S = 2.0

_task: Optional[asyncio.Task] = None
#: Each media kind and the switch that turns it on.
_SWITCHES = (("video", "video_gen_enabled"), ("image", "image_gen_enabled"))
_wake: Optional[asyncio.Event] = None


def nudge() -> None:
    """Read the servers again now (a settings save). A no-op before startup or after shutdown."""
    if _wake is not None:
        _wake.set()


async def watch(settings, *, refresh_s: float = REFRESH_S, tick_s: float = TICK_S,
                transport=None) -> None:
    """Runs until cancelled. `settings` is a callable returning the live LLM_SETTINGS."""
    last_version: Optional[str] = None
    last_read = float("-inf")
    while True:
        woken = _wake is not None and _wake.is_set()
        if _wake is not None:
            _wake.clear()
        # One try around the whole read: a settings shape that makes servers_from_settings or
        # servers_version raise must cost one tick, not end the watcher and freeze the gate's
        # verdict for the rest of the process.
        try:
            s = settings()
            on = [k for k, key in _SWITCHES if s.get(key)]
            if on:
                servers = model_servers.servers_from_settings(s)
                version = model_servers.servers_version(servers)
                if woken or version != last_version or time.monotonic() - last_read >= refresh_s:
                    # One read per server fills every kind's verdict at once.
                    await discovery.find(on[0], servers, transport=transport, fresh=True)
                    last_version, last_read = version, time.monotonic()
            else:
                last_version = None                      # switched on again: read at once
        except Exception:                                # noqa: BLE001 — never the watcher's end
            pass
        if _wake is None:
            await asyncio.sleep(tick_s)
        else:
            with suppress(TimeoutError):
                async with asyncio.timeout(tick_s):
                    await _wake.wait()


_settings: Optional[Callable[[], dict]] = None


def _enabled() -> bool:
    try:
        return bool(_settings is not None and any(_settings().get(key) for _, key in _SWITCHES))
    except Exception:                                    # noqa: BLE001 — read as off, never raise
        return False


def _start() -> None:
    global _task, _wake
    _wake = asyncio.Event()
    _task = asyncio.get_running_loop().create_task(watch(_settings))


async def _stop() -> None:
    global _task, _wake
    task, _task, _wake = _task, None, None
    if task is not None:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def follow() -> None:
    """After a settings save: start the watcher when video or images were switched on, stop it when
    both are off, otherwise wake it to read the (perhaps edited) servers now. A no-op outside the
    lifespan."""
    if _settings is None:
        return
    on = _enabled()
    if on and _task is None:
        _start()                                         # a new watcher reads at once
    elif not on and _task is not None:
        await _stop()
    else:
        nudge()


def startup(host) -> None:
    global _settings
    gate.set_exclusive_check(discovery.exclusive_for)
    _settings = lambda: host.LLM_SETTINGS                # noqa: E731
    if _enabled():
        _start()


async def shutdown(host) -> None:
    global _settings
    _settings = None
    await _stop()
    gate.set_exclusive_check(None)
