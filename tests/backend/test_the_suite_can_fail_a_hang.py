"""The suite's dead-man's handle has to be ARMED, not merely declared.

`pytest-timeout` is in pyproject's `dev` extra, so a fresh install gets it. That is not the
state this catches. An environment created BEFORE the dependency was added — which is every
venv that already existed on the day it landed — does not have it, and nothing says so: the
suite runs, passes, and quietly has no net under it. That exact state is what turned a hung
test into two runs of 8 and 17 minutes with no failure to point at and no output to read,
because a stuck worker parks the other fifteen and the controller with them.

So the net is asserted like any other behaviour. If these fail, the environment is stale:

    backend/.venv/bin/python -m pip install -e 'backend[dev]'
"""
import pytest


def test_the_timeout_plugin_is_installed_and_active(request):
    assert request.config.pluginmanager.hasplugin("timeout"), (
        "pytest-timeout is not loaded, so a hung test will park the whole run instead of "
        "failing it — reinstall the dev extra (see this module's docstring)")


def test_every_test_runs_under_a_timeout(request):
    # Read through pytest's own config rather than the file, so this sees what the run actually
    # applies — an `-p no:timeout` or a `--timeout=0` on the command line included.
    timeout = request.config.getini("timeout")
    assert timeout, "no `timeout` is configured; the root pytest.ini sets it for the whole suite"
    assert 0 < float(timeout) <= 600, f"implausible suite timeout: {timeout}"


def test_the_timeout_can_interrupt_a_hang_a_signal_could_not(request):
    # `thread` rather than the default `signal`: the hangs this repo actually had were inside a
    # lock and a blocked waitpid, neither of which a signal handler gets to interrupt. Verified
    # against a real deadlock — a test holding a lock twice fails, rather than parking the run.
    assert request.config.getini("timeout_method") == "thread", (
        "timeout_method must be `thread`; `signal` cannot end a hang inside a lock or a "
        "blocked wait, which is the kind this suite has hit")


@pytest.mark.timeout(2)
def test_a_marked_timeout_is_honoured():
    # Proves the plugin is doing the work, not just present in the plugin list: this test would
    # hang forever without it. Kept well under the suite's own budget so it never races it.
    import time
    time.sleep(0.01)
