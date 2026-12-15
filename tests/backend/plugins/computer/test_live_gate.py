"""The live Cua Driver test stays shut in an ordinary suite run: without GLYPH_LIVE_COMPUTER=1 it
skips before starting any process or looking at /Applications."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest


def test_without_the_opt_in_nothing_runs(monkeypatch):
    monkeypatch.delenv("GLYPH_LIVE_COMPUTER", raising=False)
    from tests.backend.plugins.computer import test_live_driver as live
    spawned: list = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: spawned.append(a) or None)
    looked: list = []
    real_is_file = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda self: looked.append(self) or real_is_file(self))
    reason = live.live_reason()
    assert reason and ("GLYPH_LIVE_COMPUTER" in reason or "macOS only" in reason)
    assert spawned == [] and looked == []


def test_the_module_is_skipped_in_this_run():
    from tests.backend.plugins.computer import test_live_driver as live
    if live._REASON is None:
        pytest.skip("the person opted in to the live test (GLYPH_LIVE_COMPUTER=1)")
    assert live.pytestmark.args[0] is True
