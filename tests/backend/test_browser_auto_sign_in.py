"""A desk run handed an account starts signed in (30/11): the browser signs in by code before the
run's first action, so the model never goes looking for a login. Measured that day: a Tester that was
never told about `sign_in` typed "$GLYPH_BETA_ADMIN_PASSWORD" into the field, ssh'd to the server and
spent 14 minutes not getting in."""
import pytest

from glyph.knowledge.surfaces import Account
from glyph.tools.browser import BrowserArgs, BrowserTool
from tests.backend.test_browser_sign_in import _FakePage

ACC = Account(name="glyph-user", username="u@x.test", password="s3cret", sign_in_url="http://x.test/login")


class _RejectingPage(_FakePage):
    """The form is sent and the app stays on its sign-in page, password field and all."""
    async def wait_for_load_state(self, *a, **kw):
        pass


def _tool(page) -> tuple[BrowserTool, list]:
    tool = BrowserTool(vision=False, accounts=[ACC])
    tool._page = page                                   # bypass browser startup
    tool._LEAVE_SIGN_IN_S = 0.2
    seen = []

    async def dispatch(args):
        seen.append((args.action, page.url))
        return {"ok": True, "url": page.url}
    tool._dispatch = dispatch
    return tool, seen


@pytest.mark.asyncio
async def test_the_first_action_runs_signed_in_and_says_so():
    page = _FakePage()
    tool, seen = _tool(page)
    tool.auto_account = "glyph-user"

    out = await tool.run(BrowserArgs(action="navigate", url="http://x.test/app/2/assets"))

    assert ("input[type=password]", "s3cret") in page.filled and page.submitted
    assert seen == [("navigate", "http://x.test/dashboard")]      # after the sign-in, not before
    assert "glyph-user" in out["signed_in"] and "s3cret" not in str(out)
    page.filled.clear()
    await tool.run(BrowserArgs(action="read"))
    assert page.filled == []                                      # once, not on every action
    assert tool._pw is None, "a real browser was started behind the fake page"


@pytest.mark.asyncio
async def test_a_sign_in_that_does_not_take_is_said_and_nothing_else_is_done():
    page = _RejectingPage()
    tool, seen = _tool(page)
    tool.auto_account = "glyph-user"

    out = await tool.run(BrowserArgs(action="navigate", url="http://x.test/app"))

    assert out["ok"] is False and "stayed on its sign-in page" in out["error"]
    assert "do not look for passwords" in out["error"] and seen == []
    await tool.run(BrowserArgs(action="read"))
    assert seen == [("read", "http://x.test/login")]              # tried once; the run goes on


@pytest.mark.asyncio
async def test_without_an_account_to_start_with_nothing_signs_in():
    page = _FakePage()
    tool, seen = _tool(page)
    await tool.run(BrowserArgs(action="read"))
    assert page.filled == [] and seen == [("read", "http://x.test/login")]


@pytest.mark.parametrize("kind", ["test_pr", "hunt", "investigate"])
def test_every_desk_run_given_an_account_starts_signed_in(tmp_path, kind):
    from glyph.agent.desk_kinds import wire_hunt, wire_test
    from glyph.agent.investigate import wire_investigate
    from glyph.tools.base import ToolRegistry
    wire = {"test_pr": wire_test, "hunt": wire_hunt, "investigate": wire_investigate}[kind]
    reg = ToolRegistry([BrowserTool()])
    wire(reg, {"kind": kind}, str(tmp_path), {"http://x.test"}, accounts=[ACC])
    assert reg.get("browser").auto_account == "glyph-user"


def test_the_testers_directive_says_who_signs_in_and_never_claims_it_already_is():
    from glyph.github.desk_test import test_directive
    text = test_directive({"number": 1, "title": "t", "body": "b"}, where="on beta", found="", diff="",
                          app_url="https://beta.x.test", app_reason="", checks=[], admin=True,
                          account="glyph-admin")
    assert "signs the browser in as `glyph-admin` before your first browser action" in text
    assert "You are signed in" not in text and "It is an admin" in text
