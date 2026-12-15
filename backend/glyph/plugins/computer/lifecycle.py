"""Computer use's lifespan work. The instances it builds are the HOST's (`server.computer_controller`,
`server.computer_setup`, and `app.state`), where build_registry, the routes and the engine's
listeners reach them.

Building them starts nothing: no daemon, no driver process, no connection, no download. The driver
is connected the first time an attended run's `computer` call needs it (decision D11); the install
runs only from the Settings button."""
from __future__ import annotations

import asyncio
import contextlib


def startup(host) -> None:
    from glyph.plugins.computer import driver
    from glyph.plugins.computer.control import Controller
    from glyph.plugins.computer.setup import DriverSetup
    # Late-bound through the module, so a test's patch of `driver.real_manager` reaches it.
    host.computer_controller = Controller(manager_factory=lambda: driver.real_manager(),
                                          ensure_daemon=lambda: driver.ensure_daemon(),
                                          driver_bundle=lambda: driver.bundle_id())
    host.computer_setup = DriverSetup()
    host.engine.stop_listeners.append(host.computer_controller.halt)
    host.engine.end_listeners.append(host.computer_controller.release)
    host.app.state.computer_controller = host.computer_controller
    host.app.state.computer_setup = host.computer_setup


async def shutdown(host) -> None:
    # A running install is cancelled and awaited first: its own `finally` removes the staging
    # folder and the partial download.
    task = getattr(getattr(host, "computer_setup", None), "_task", None)
    if task is not None and not task.done():
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
    ctl = getattr(host, "computer_controller", None)
    if ctl is not None:
        with contextlib.suppress(Exception):
            await ctl.shutdown()
