"""Where computer use may never be: not installed, not a sub-agent, not an unattended run, not a
session kind that may not act — and the fence that keeps the real driver out of a test run."""
from __future__ import annotations

import pytest

from glyph import plugins
from glyph.agent.engine import (PLAN_LEAF_DISABLED, SUB_AGENT_DISABLED, UNATTENDED_GATES,
                                _run_kind_blocked_tools, unattended_decision)
from glyph.plugins import RunFacts, builtin
from glyph.plugins.computer import PLUGIN, driver


def test_the_net_says_the_driver_is_not_installed():
    assert driver.installed() is False
    assert PLUGIN.why_inactive(RunFacts(registered=frozenset({"computer"}), asks_computer=True)) \
        == "Cua Driver is not installed (Settings → Computer use)"


def test_the_fence_is_up_under_the_net():
    with pytest.raises(driver.RealDriverForbidden):
        driver.fence()


def test_the_net_points_applications_at_an_empty_temp_folder(tmp_path):
    assert str(driver.APPLICATIONS).startswith(str(tmp_path))
    assert driver.app_path() == driver.APPLICATIONS / "CuaDriver.app"
    assert driver.binary_path() == driver.app_path() / "Contents/MacOS/cua-driver"


def test_active_on_evidence_and_only_for_the_top_level():
    f = RunFacts(computer_ready=True, registered=frozenset({"computer"}), asks_computer=True)
    assert PLUGIN.active_when(f)
    assert "computer" in plugins.evidence_tools(None, f)
    assert "computer" not in plugins.evidence_tools(None, f, top_level=False)
    f2 = RunFacts(computer_ready=True, registered=frozenset({"computer"}), native_mac_app=True)
    assert PLUGIN.active_when(f2)


@pytest.mark.parametrize("facts, why", [
    (RunFacts(computer_ready=True, registered=frozenset({"computer"})),
     "neither the message nor the project points at a native Mac app"),
    (RunFacts(computer_ready=True, asks_computer=True),
     "not available in this run (a sub-agent, an unattended run, or a session kind that may not act)"),
    (RunFacts(computer_ready=True, registered=frozenset({"computer"}), asks_computer=True,
              disabled_tools=frozenset({"computer"})),
     "the computer tool is switched off for this project"),
])
def test_why_inactive(facts, why):
    assert not PLUGIN.active_when(facts)
    assert PLUGIN.why_inactive(facts) == why
    assert plugins.price(PLUGIN, None, facts) == 0


def test_a_browser_in_use_keeps_the_tool_and_says_so_every_turn():
    """The next message need not name the browser: "go to dev.oldboys.pw" is enough."""
    f = RunFacts(computer_ready=True, registered=frozenset({"computer"}),
                 browser_in_use="Google Chrome")
    assert PLUGIN.active_when(f)
    assert "computer" in plugins.evidence_tools(None, f)
    said = dict(plugins.contributors(f))
    line = said["computer_browser"]
    assert "Google Chrome" in line and "url" in line and "`browser` tool" in line


def test_no_browser_in_use_says_nothing():
    f = RunFacts(computer_ready=True, registered=frozenset({"computer"}), asks_computer=True)
    assert "computer_browser" not in dict(plugins.contributors(f))


async def test_the_run_facts_read_the_browser_from_the_session(db):
    import json

    from glyph.plugins.facts import gather_run_facts

    class _Store:
        def list_skills(self):
            return []

    await db.add_tool_event("e1", "s1", "computer", json.dumps({"action": "open", "app": "Safari"}),
                            json.dumps({"ok": True, "app": "Safari", "bundle_id": "com.apple.Safari"}),
                            True)
    f = await gather_run_facts(db, _Store(), project_id="", session={}, settings={}, engine="",
                               session_id="s1")
    assert f.browser_in_use == "Safari"
    other = await gather_run_facts(db, _Store(), project_id="", session={}, settings={}, engine="",
                                   session_id="s2")
    assert other.browser_in_use == ""


def test_the_package_is_the_last_plugin():
    assert builtin.PLUGINS[-1] is PLUGIN
    assert PLUGIN.top_level_only
    assert PLUGIN.on_request == ("computer",)


@pytest.mark.parametrize("session", [
    {"kind": "scheduled"}, {"kind": "ideas"}, {"kind": "survey"}, {"kind": "check"},
    {"kind": "github"}, {"kind": "review"}, {"kind": "explore"},
    {"kind": "normal", "unattended": 1}, {"kind": "", "unattended": True},
])
def test_kinds_that_may_not_operate_an_app(session):
    assert "computer" in _run_kind_blocked_tools(session)


@pytest.mark.parametrize("session", [{"kind": "normal"}, {"kind": ""}, {}, None])
def test_a_normal_attended_session_may(session):
    assert "computer" not in _run_kind_blocked_tools(session)


def test_no_sub_agent_has_it():
    assert "computer" in SUB_AGENT_DISABLED
    assert "computer" in PLAN_LEAF_DISABLED


def test_the_unattended_gate_refuses():
    assert UNATTENDED_GATES["computer"][0] is False
    allow, said = unattended_decision("computer")
    assert allow is False
    assert said.startswith("refused to operate an app on the person's Mac")


def test_a_shell_child_cannot_reach_osascript_or_open_by_name(tmp_path):
    """The net's second layer: a program a shell starts by name is the test's stub, not the real one."""
    import subprocess
    for name in ("osascript", "open", "shortcuts"):
        out = subprocess.run(["/bin/sh", "-c", f"{name} -e 'beep'"], capture_output=True, text=True)
        assert out.returncode == 97 and "blocked in the test suite" in out.stderr, (name, out)
