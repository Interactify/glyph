"""The model asks for an account by name; the tool holds the value and types it."""
import pytest

from glyph.knowledge.surfaces import Account
from glyph.tools.browser import BrowserArgs, BrowserTool


class _FakePage:
    """Just enough Playwright surface for the sign-in path."""
    def __init__(self, fields=("input[type=password]", "input[type=email]")):
        self.url = "http://x.test/login"
        self.filled: list[tuple[str, str]] = []
        self.submitted = False
        self._fields = fields

    def is_closed(self):
        # `_ensure_page` asks this of whatever page it is handed, and reads any exception as "that
        # tab is gone" — so a fake without it was discarded and a real driver + Chromium launched
        # behind it, outliving the whole pytest session. Answering keeps the bypass a bypass.
        return False

    async def goto(self, url, **kw):
        self.url = url

    async def query_selector(self, selector):
        return object() if selector in self._fields else None

    async def fill(self, selector, value):
        self.filled.append((selector, value))

    async def press(self, selector, key):
        self.submitted = key == "Enter"

    async def wait_for_selector(self, selector, **kw):
        found = await self.query_selector(selector)
        if found is None:
            raise TimeoutError(f"waiting for {selector}")
        return found

    async def wait_for_load_state(self, *a, **kw):
        self.url = "http://x.test/dashboard"


class _ClientRenderedPage(_FakePage):
    """A single-page app: the document parses, and THEN a framework paints the form.

    Measured against the real Acme app on 2026-09-03 — a Vue SPA behind
    `dev.acme.test:8484/app`. At `domcontentloaded` there is no password field on EITHER
    `/app` or `/app/login`; it appears about a second later. So a single `query_selector` right
    after `goto` can never see it, and the advice the old error gave ("set the account's
    sign_in_url") could not have helped on any URL — the form is not in the served HTML at all."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self._painted = False

    async def query_selector(self, selector):
        return await super().query_selector(selector) if self._painted else None

    async def wait_for_selector(self, selector, **kw):
        self._painted = True                      # the framework gets there while we wait
        return await super().query_selector(selector)


@pytest.mark.asyncio
async def test_sign_in_types_the_password_without_returning_it():
    page = _FakePage()
    tool = BrowserTool(vision=False,
                       accounts=[Account(name="internal-admin", username="admin@x.test",
                                         password="s3cret", sign_in_url="http://x.test/login")])
    tool._page = page                      # bypass browser startup

    res = await tool._sign_in(BrowserArgs(action="sign_in", account="internal-admin"))

    assert res["ok"] is True and res["signed_in_as"] == "internal-admin"
    assert "s3cret" not in str(res)                       # not in the model's context
    assert ("input[type=password]", "s3cret") in page.filled
    assert ("input[type=email]", "admin@x.test") in page.filled
    assert page.submitted is True


@pytest.mark.asyncio
async def test_an_unknown_account_is_an_honest_error():
    tool = BrowserTool(vision=False, accounts=[])
    tool._page = _FakePage()
    res = await tool._sign_in(BrowserArgs(action="sign_in", account="nobody"))
    assert res["ok"] is False and "nobody" in res["error"]


@pytest.mark.asyncio
async def test_a_page_with_no_password_field_is_reported_not_guessed():
    page = _FakePage(fields=())
    tool = BrowserTool(vision=False,
                       accounts=[Account(name="a", username="u", password="p",
                                         sign_in_url="http://x.test/login")])
    tool._page = page
    res = await tool._sign_in(BrowserArgs(action="sign_in", account="a"))
    assert res["ok"] is False and "password field" in res["error"]


@pytest.mark.asyncio
async def test_an_account_without_a_sign_in_url_is_refused():
    # otherwise the password is typed into whatever page the browser had wandered to
    page = _FakePage()
    tool = BrowserTool(vision=False,
                       accounts=[Account(name="a", username="u", password="s3cret")])
    tool._page = page

    res = await tool._sign_in(BrowserArgs(action="sign_in", account="a"))

    assert res["ok"] is False and "sign_in_url" in res["error"]
    assert page.filled == []          # nothing was typed anywhere
    assert "s3cret" not in str(res)


@pytest.mark.asyncio
async def test_a_page_that_echoes_the_password_still_does_not_leak_it():
    # the password contains a quote deliberately: scrubbing json.dumps(result) escapes it to \"
    # and the raw replace misses it entirely — walking the structure (redact_obj) does not.
    tool = BrowserTool(vision=False,
                       accounts=[Account(name="a", username="u", password='he"llo')])
    tool._page = _FakePage()               # bypass browser startup

    async def _echo(args):
        return {"ok": True, "text": 'your password is he"llo'}
    tool._dispatch = _echo

    out = await tool.run(BrowserArgs(action="read"))
    assert 'he"llo' not in str(out) and "[redacted]" in out["text"]
    assert tool._pw is None, "a real browser was started behind the fake page"


@pytest.mark.asyncio
async def test_sign_in_waits_for_a_form_a_single_page_app_paints_late():
    """The whole reason `wait_for_selector` and not `query_selector`.

    A server-rendered login page has its form in the HTML, so asking once at `domcontentloaded`
    works and this defect stayed invisible. Every client-rendered app answers "no password field on
    <url>" instead, which reads like a wrong URL and is not one."""
    page = _ClientRenderedPage()
    tool = BrowserTool(vision=False,
                       accounts=[Account(name="dev-admin", username="admin@x.test",
                                         password="s3cret", sign_in_url="http://x.test/app")])
    tool._page = page

    res = await tool._sign_in(BrowserArgs(action="sign_in", account="dev-admin"))

    assert res["ok"] is True, res
    assert ("input[type=password]", "s3cret") in page.filled
    assert "s3cret" not in str(res)


@pytest.mark.asyncio
async def test_a_page_that_never_paints_a_form_is_still_an_honest_error():
    """Waiting must not turn "this is not a sign-in page" into a hang or a false success."""
    page = _ClientRenderedPage(fields=())
    tool = BrowserTool(vision=False,
                       accounts=[Account(name="dev-admin", username="admin@x.test",
                                         password="s3cret", sign_in_url="http://x.test/app")])
    tool._page = page
    res = await tool._sign_in(BrowserArgs(action="sign_in", account="dev-admin"))
    assert res["ok"] is False
    assert "password field" in res["error"]
