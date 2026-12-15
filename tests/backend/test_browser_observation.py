"""The browser has never watched itself: before this, `grep -rE 'page\\.on\\(' backend/glyph`
returned nothing at all, so a run could not say what the app asked for or what came back."""
import inspect
from types import SimpleNamespace

import pytest

from glyph.tools.browser import BrowserTool, Seen


class _FakePage:
    """Just enough Playwright surface to attach observers and fire events at them."""

    def __init__(self, url="http://x.test/"):
        self.handlers: dict[str, list] = {}
        self.url = url

    def on(self, event, fn):
        self.handlers.setdefault(event, []).append(fn)

    async def goto(self, *a, **kw):
        pass


class _FakeResponse:
    def __init__(self, url, status=200, body='{"id": 1}', ctype="application/json", method="GET",
                 resource_type="xhr"):
        self.url = url
        self.status = status
        self.headers = {"content-type": ctype}
        self.request = SimpleNamespace(method=method, resource_type=resource_type)
        self._body = body

    async def text(self):
        return self._body


class _RequestWeCannotAsk:
    """A request that answers `method` and refuses `resource_type` — the one field this recorder
    reads that Playwright's own docs call a property rather than a method, and the shape a wrong
    guess about it produces."""

    method = "GET"

    @property
    def resource_type(self):
        raise RuntimeError("this request will not say what it was")


class _NotWhatWeAssumed:
    """A payload whose every attribute raises — the shape Playwright is NOT documented to send, and
    the one a handler must survive anyway."""

    def __getattr__(self, name):
        raise RuntimeError(f"the event payload has no {name}")


async def _fire(page, event, payload):
    """Deliver one event to every handler the page registered, awaiting the async ones."""
    for fn in page.handlers.get(event, []):
        out = fn(payload)
        if inspect.isawaitable(out):
            await out


def test_drain_returns_what_was_seen_and_then_forgets_it():
    t = BrowserTool()
    t._seen = [Seen(kind="response", method="GET", url="/a", status=200,
                    body_shape="{}", text="", at=1.0)]
    assert [s.url for s in t.drain_seen()] == ["/a"]
    assert t.drain_seen() == [], "a second drain must not repeat the first one's facts"


def test_a_credential_is_redacted_from_a_recorded_url_and_from_a_recorded_body():
    """A recorded URL and a recorded body are both persisted and shown to a human, so both are
    subject to the same rule as every other thing leaving this tool.

    The body is the field that matters most, and the one a URL-only scrub leaves behind: a sign-in's
    own `POST` answers with `content-type: application/json`, which is exactly what `_body_text`
    captures verbatim, so a password or a session token echoed in that response lands in `text`."""
    from glyph.knowledge.surfaces import Account
    t = BrowserTool(accounts=[Account(name="a", username="u@x.test", password="s3cret")])
    t._seen = [Seen(kind="response", method="POST", url="/login?pw=s3cret", status=200,
                    body_shape="", text='{"password": "s3cret"}', at=1.0)]

    got = t.drain_seen()[0]
    assert "s3cret" not in got.url
    assert "s3cret" not in got.text, "a captured JSON body is where a credential actually lands"
    # Every field, not the two named above: a field added later is covered by the same rule.
    assert "s3cret" not in str(got)


@pytest.mark.asyncio
async def test_listeners_are_attached_to_a_new_page():
    t = BrowserTool()
    page = _FakePage()
    t._attach_observers(page)
    for event in ("response", "console", "pageerror"):
        assert page.handlers.get(event), f"nothing listens for {event!r}"


@pytest.mark.asyncio
async def test_a_page_is_watched_from_the_moment_it_is_created():
    """A recorder nobody calls records nothing. `_ensure_page` is the one place a page comes from,
    so it is the one place the observers can be attached before the first request goes out."""
    t = BrowserTool()
    page = _FakePage()

    async def _new_page():
        return page

    async def _new_context():
        # the browser gives the tool its own context, so a second tab can be opened beside the first
        return SimpleNamespace(new_page=_new_page, on=lambda *a, **k: None)

    t._pw = object()                       # already "started" — only the context and page are made
    t._browser = SimpleNamespace(new_context=_new_context, is_connected=lambda: True)

    await t._ensure_page()

    assert page.handlers.get("response"), "a page was created without observers"


@pytest.mark.asyncio
async def test_a_same_origin_response_is_recorded_with_its_method_status_and_body():
    t = BrowserTool()
    page = _FakePage()
    t._attach_observers(page)

    await _fire(page, "response", _FakeResponse("http://x.test/api/projects", method="POST",
                                                status=201, body='{"id": 4711}'))

    seen = t.drain_seen()
    assert len(seen) == 1, "a same-origin response is the thing this recorder exists for"
    seen = seen[0]
    assert (seen.kind, seen.method, seen.status) == ("response", "POST", 201)
    assert seen.url == "http://x.test/api/projects"
    assert seen.text == '{"id": 4711}', "the body is what a later step reduces to a shape"


@pytest.mark.asyncio
async def test_who_issued_the_request_is_recorded_because_only_here_can_it_be_observed():
    """A navigation is the tester typing a URL or clicking a link; an xhr is the app asking for
    something itself. Downstream a 404 means opposite things in those two cases, and by then the
    distinction is gone — nothing but the live request object knows which it was."""
    t = BrowserTool()
    page = _FakePage()
    t._attach_observers(page)

    await _fire(page, "response", _FakeResponse("http://x.test/app", ctype="text/html",
                                                resource_type="document"))
    await _fire(page, "response", _FakeResponse("http://x.test/api/projects", resource_type="xhr"))

    assert [(s.url.rsplit("/", 1)[-1], s.resource_type) for s in t.drain_seen()] == [
        ("app", "document"), ("projects", "xhr")]


@pytest.mark.asyncio
async def test_a_response_whose_resource_type_cannot_be_read_is_still_recorded():
    """The status and the body are what a recording is FOR; who asked is one extra field on top.
    Reading it inline throws the whole observation away when the assumption about it is wrong —
    the same trade `_body_text` already makes for a body it cannot fetch."""
    t = BrowserTool()
    page = _FakePage()
    t._attach_observers(page)

    response = _FakeResponse("http://x.test/api/projects")
    response.request = _RequestWeCannotAsk()
    await _fire(page, "response", response)

    seen = t.drain_seen()
    assert len(seen) == 1, "one unreadable field must not cost the whole observation"
    assert seen[0].resource_type == "", "unknown is its own answer, not a guess at one"


@pytest.mark.asyncio
async def test_a_third_party_response_is_not_recorded():
    """Same-origin only. An analytics beacon's 404 is not this product's behaviour, and a recording
    full of other people's traffic is one nobody reads."""
    t = BrowserTool()
    page = _FakePage()
    t._attach_observers(page)

    await _fire(page, "response", _FakeResponse("http://x.test/api/a"))
    await _fire(page, "response", _FakeResponse("https://cdn.other.test/widget.js", ctype="text/plain"))

    assert [s.url for s in t.drain_seen()] == ["http://x.test/api/a"]


@pytest.mark.asyncio
async def test_the_first_response_of_a_navigation_is_not_lost_to_about_blank():
    """A page that has not committed a navigation yet reports `about:blank`, which has no origin —
    so a filter that asked only the page would drop the main document's own response. Whether
    Playwright has committed `page.url` by the time the event fires is not measured here; the URL
    the tool was told to open is remembered so the question does not have to be answered."""
    t = BrowserTool()
    page = _FakePage(url="about:blank")
    t._origin = "http://x.test"
    t._attach_observers(page)

    await _fire(page, "response", _FakeResponse("http://x.test/app", ctype="text/html"))

    assert [s.url for s in t.drain_seen()] == ["http://x.test/app"]


@pytest.mark.asyncio
async def test_nothing_is_recorded_while_there_is_no_origin_to_compare_against():
    """The other reading of the `about:blank` problem is to be permissive while the origin is
    unknown, and it is the wrong one. Before the first navigate the page reports `about:blank` and
    the tool has never been told a URL, so a filter that admitted everything in that state would
    record every third party's traffic — response bodies included — as this product's own."""
    t = BrowserTool()
    page = _FakePage(url="about:blank")
    t._attach_observers(page)

    await _fire(page, "response", _FakeResponse("https://cdn.other.test/widget.json"))

    assert t.drain_seen() == [], "an unknown origin must match nothing, not everything"


@pytest.mark.asyncio
async def test_a_recording_stops_growing_at_the_cap():
    """The buffer is held in memory for a whole session and then persisted whole, so a page that
    polls must not be able to grow it without bound. What the cap costs is pinned here too: past it
    the recording is TRUNCATED and nothing says so."""
    from glyph.tools.browser import MAX_SEEN
    t = BrowserTool()
    page = _FakePage()
    t._attach_observers(page)
    t._seen = [Seen(kind="response", method="GET", url="http://x.test/api/early", status=200,
                    body_shape="", text="", at=1.0)] * MAX_SEEN

    await _fire(page, "response", _FakeResponse("http://x.test/api/late"))

    seen = t.drain_seen()
    assert len(seen) == MAX_SEEN, "the cap is a cap — an unbounded buffer is the thing it prevents"
    assert not [s for s in seen if s.url.endswith("/late")], \
        "the EARLIEST facts are the ones kept: a flow's first requests are what a later run is compared against"


@pytest.mark.asyncio
async def test_a_console_warning_is_not_recorded_and_an_error_is():
    """A third-party widget's deprecation warnings would bury the one line that matters, and noise
    is what gets a feature switched off within a week."""
    t = BrowserTool()
    page = _FakePage()
    t._attach_observers(page)

    await _fire(page, "console", SimpleNamespace(type="warning", text="deprecated"))
    await _fire(page, "console", SimpleNamespace(type="log", text="hello"))
    await _fire(page, "console", SimpleNamespace(type="error", text="TypeError: x is undefined"))

    seen = t.drain_seen()
    assert len(seen) == 1, "exactly the error, and neither of the two quieter messages"
    assert seen[0].kind == "console-error" and seen[0].text == "TypeError: x is undefined"


@pytest.mark.asyncio
async def test_an_unhandled_rejection_is_recorded_as_a_page_error():
    t = BrowserTool()
    page = _FakePage()
    t._attach_observers(page)

    await _fire(page, "pageerror", SimpleNamespace(message="Uncaught (in promise) 404"))

    seen = t.drain_seen()
    assert len(seen) == 1
    assert seen[0].kind == "page-error" and "404" in seen[0].text


@pytest.mark.asyncio
async def test_a_handler_never_raises_into_playwrights_event_loop():
    """The blast radius, and the reason every body is wrapped.

    These listeners live on the page every caller of this tool shares, and Playwright does not keep
    a handler's exception local: it stores it on the connection and raises it out of the next API
    call anyone makes (`_connection.py:494` and `_inner_send`, read in playwright 1.60.0). So one
    bad assumption about an event payload surfaces as a failed `goto` in a capability that never
    asked to be watched."""
    t = BrowserTool()
    page = _FakePage()
    t._attach_observers(page)

    for event in ("response", "console", "pageerror"):
        await _fire(page, event, _NotWhatWeAssumed())

    assert t.drain_seen() == [], "a payload we could not read must record nothing, not half a fact"
