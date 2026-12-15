"""The first real recording: sign in, drive one declared journey twice, keep what both runs did.

Everything below the browser is already covered (test_observe_shape / _stable / _classify /
_record). What is exercised here is the wiring nothing had ever driven — which drain belongs to the
journey and which to the sign-in, that the body is reduced to a shape before two runs are compared,
that a run which observed nothing cannot erase one that did, and that the two kinds of empty reach
the caller as different answers rather than as one flat `[]`.

The harness idiom is test_journey_config.py's for the endpoint and test_session_deliver_api.py's for
the core: a real `run_journey` driving a fake browser, so the runner's own step handling is part of
what is measured rather than mocked away."""
import json
import os

import pytest
from fastapi.testclient import TestClient

from glyph import server
from glyph.knowledge.surfaces import Account, Surface, dump
from glyph.server import app
from glyph.tools.browser import Seen


def _seen(url, status=200, text="", kind="response", method="GET", resource_type="xhr"):
    """One observation as the RECORDER makes it — `body_shape` empty, because the recorder does not
    interpret (browser.py, `Seen`). Whoever consumes these has to reduce the body itself, and a test
    that pre-filled the shape here would never notice that nobody does."""
    return Seen(kind=kind, method=method, url=url, status=status, body_shape="",
                text=text, at=1.0, resource_type=resource_type)


LOGIN = "http://localhost:3000/app/login"
LANDED = "http://localhost:3000/app"


class FakePage:
    """The one thing a caller can ask the tool AFTER `sign_in` has returned: where the browser is.

    Reading `url` is an await point in the real tool, so it is one here: it is a moment at which the
    login page's already-fired events get dispatched. `run` is the other. Whichever the code under
    test reaches first is the drain the late traffic lands in — which is exactly the difference this
    fake exists to expose, and why the lateness is not simply handed to one drain or the other."""

    def __init__(self, owner):
        self._owner = owner

    @property
    def url(self) -> str:
        self._owner.url_polls += 1
        self._owner._tick()
        return self._owner._url


class FakeBrowser:
    """A `BrowserTool` as far as `_observe_core` and `run_journey` are concerned.

    `during_signin` is handed over while `sign_in` runs and `during_run` while the journey's click
    runs, which is the whole point: the two are separable only if the code under test drains
    between them.

    `after_signin` and `on_landing` are the two buckets the real app actually produces, and they sit
    on opposite sides of the boundary:

    * `after_signin` is the login page's own error handshake. `_sign_in` returns while the browser
      is STILL on the login page (measured — it reports `url: .../app/login`), so this is dispatched
      at whatever the next await happens to be. It is released on the first `_tick` from either side
      rather than handed to a drain, so a recorder that does not wait for the browser to leave the
      sign-in page collects it as the journey's.
    * `on_landing` is what the app fetches once it HAS left — released a tick after the URL changes,
      so a recorder that waits for the network to settle instead of for the page to change collects
      it as the sign-in's and loses it.

    `starts_landed` is the server-rendered case: the redirect completed before `sign_in` returned,
    so the browser is already off the sign-in page and there is nothing to wait for. `url_polls`
    counts how often the boundary asked, which is the only way to see a wait that is spinning out
    its whole timeout for nothing.

    `leaves_after` may be set past `RUNAWAY` for an app that never leaves the sign-in page at all.
    The URL then changes anyway at `RUNAWAY` — not because a real app would, but because a wait that
    has lost its bound must fail an assertion on `url_polls` rather than hang the whole suite."""

    #: See `leaves_after`. Far above what a bounded wait can reach, far below forever.
    RUNAWAY = 60

    def __init__(self, during_run, during_signin=(), after_signin=(), on_landing=(), *,
                 click_ok=True, sign_in_ok=True, leaves_after: int = 2,
                 starts_landed: bool = False):
        self._during_run = list(during_run)
        self._during_signin = list(during_signin)
        self._after_signin = list(after_signin)
        self._on_landing = list(on_landing)
        self._click_ok = click_ok
        self._sign_in_ok = sign_in_ok
        self._leaves_after = leaves_after
        self._ticks = 0
        self._url = LANDED if starts_landed else LOGIN
        self._buf: list = []
        self._page = FakePage(self)
        self.url_polls = 0
        self.signed_in_as: str | None = None
        self.closed = False

    def _tick(self) -> None:
        """One await point. The login page's traffic is dispatched at the first one; the browser
        leaves the sign-in page a couple of polls later, the way a client-rendered app does; and
        what the landed app fetches arrives after THAT, never on the same tick as the change."""
        self._ticks += 1
        if self._after_signin:
            self._buf.extend(self._after_signin)
            self._after_signin = []
        if self._ticks > self._leaves_after and self._on_landing:
            self._buf.extend(self._on_landing)
            self._on_landing = []
        if self._ticks >= min(self._leaves_after, self.RUNAWAY):
            self._url = LANDED

    async def run(self, args):
        if args.action == "sign_in":
            if not self._sign_in_ok:
                return {"ok": False, "error": "no password field appeared"}
            self.signed_in_as = args.account
            self._buf.extend(self._during_signin)
            # The shape the real `_sign_in` returns. `url` is wherever the browser happens to be
            # when it returns — still the login page on a client-rendered app, already the landed
            # page on a server-rendered one — which is the whole reason a caller cannot treat it as
            # "the sign-in is over". `sign_in_page` is the page the credential was typed into, and
            # is the same either way.
            return {"ok": True, "signed_in_as": args.account, "url": self._url,
                    "sign_in_page": LOGIN}
        self._tick()
        if args.action == "read":
            return {"ok": True, "url": LANDED,
                    "elements": [{"index": 0, "name": "Danske Spil A/S"}]}
        if args.action == "click":
            self._buf.extend(self._during_run)
            return {"ok": self._click_ok}
        return {"ok": True}

    def drain_seen(self) -> list:
        out, self._buf = self._buf, []
        return out

    async def close(self):
        self.closed = True


def _fakes(monkeypatch, *browsers):
    """Hand `_observe_core` these tools, in order, and remember them. `BrowserTool` is imported
    inside the function under test, so the module attribute is what has to be replaced."""
    import glyph.tools.browser as browsermod
    made = list(browsers)
    queue = list(browsers)

    def _make(*_a, **_kw):
        return queue.pop(0)

    monkeypatch.setattr(browsermod, "BrowserTool", _make)
    return made


def _journey_file(root: str, *, name: str = "pick-a-client") -> None:
    """The real one, shape for shape: no `goto`, because signing in already left the browser on the
    app and this app keeps its session in memory."""
    d = os.path.join(root, ".glyph", "journeys")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "flow.yaml"), "w", encoding="utf-8") as fh:
        fh.write(f"name: {name}\nas: dev-admin\nsteps:\n  - click: \"Danske Spil A/S\"\n")


async def _project(db, tmp_path, *, account: str = "dev-admin") -> Surface:
    server.app.state.db = db
    await db.create_project("p1", "P", root_dir=str(tmp_path))
    await db.set_project_surfaces("p1", dump(
        [Surface(name="app", url="http://localhost:3000/app", account=account)],
        [Account(name="dev-admin", username="u", password="p",
                 sign_in_url="http://localhost:3000/app")]))
    _journey_file(str(tmp_path))
    return Surface(name="app", url="http://localhost:3000/app", account=account)


def _stored(pid: str, name: str = "pick-a-client") -> dict:
    with open(os.path.join(server.project_dir(pid), "observe", f"{name}.json"),
              encoding="utf-8") as fh:
        return json.load(fh)


# --- what a recording IS ---------------------------------------------------

async def test_only_what_both_runs_did_is_recorded(db, tmp_path, monkeypatch):
    """The reason the journey is run twice at all. A request that happened once may have depended
    on timing or on data, and pinning it produces a test that fails for reasons the code did not
    cause."""
    surface = await _project(db, tmp_path)
    _fakes(monkeypatch,
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 1}'),
                        _seen("http://localhost:3000/api/once", text='{"id": 1}')]),
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 2}')]))

    res = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert res["ok"] is True, res
    assert [f["url_pattern"] for f in res["tests"]] == ["/api/clients"]
    assert res["attention"] == []


async def test_the_body_is_reduced_to_a_shape_before_the_two_runs_are_compared(db, tmp_path,
                                                                               monkeypatch):
    """The recorder leaves `body_shape` empty on purpose and nothing else fills it in, so a caller
    that forgets to reduce the body compares every response by status alone — every endpoint agrees
    with itself and the recording claims a contract nobody has.

    The two runs return different VALUES of the same shape, which is exactly what two runs of one
    flow do, and the fact must still be recorded — with the shape on it."""
    surface = await _project(db, tmp_path)
    _fakes(monkeypatch,
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 1, "name": "a"}')]),
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 7, "name": "b"}')]))

    res = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert res["ok"] is True, res
    assert [f["body_shape"] for f in res["tests"]] == ["{id:int,name:str}"]


async def test_a_shape_that_changed_between_the_runs_is_not_recorded(db, tmp_path, monkeypatch):
    """The other half of the same wiring, and the one that fails LOUDLY when the reduction is
    skipped: with `body_shape` left empty these two are one fact, and the recording asserts a shape
    that only one of the two runs produced."""
    surface = await _project(db, tmp_path)
    _fakes(monkeypatch,
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 1}')]),
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": "one"}')]))

    res = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert res["ok"] is False, res
    assert res["tests"] == [] and res["attention"] == []


async def test_an_error_is_not_described_as_if_its_message_were_a_response_body(db, tmp_path,
                                                                                monkeypatch):
    """`shape_of` describes a response BODY. For the two error kinds `text` is a message — which is
    what `stable.py` reads it as — so running it through the body reducer puts a meaningless field
    in the fact's key.

    Here the same script error is thrown twice and Playwright captures its message only once (a
    `console.error()` with no arguments carries no text at all). Shaped, the two runs claim "text"
    and "empty" and the defect drops out of the recording for a reason that has nothing to do with
    the app. The message itself is still not asserted — only one run said it — which is
    `stable_across`'s rule and not this layer's."""
    surface = await _project(db, tmp_path)
    _fakes(monkeypatch,
           FakeBrowser([_seen("http://localhost:3000/app", status=0, kind="console-error",
                              method="", resource_type="", text="x is not a function")]),
           FakeBrowser([_seen("http://localhost:3000/app", status=0, kind="console-error",
                              method="", resource_type="", text="")]))

    res = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert res["ok"] is True, res
    assert [f["kind"] for f in res["attention"]] == ["console-error"]
    assert res["attention"][0]["messages"] == ()      # a tuple: a Fact is frozen, and the JSON
                                                      # boundary turns it into a list on the way out


async def test_the_sign_in_is_not_part_of_what_the_journey_did(db, tmp_path, monkeypatch):
    """Signing in is the precondition, not the flow. It happens identically in both runs, so a
    recorder that drains only AFTER the journey files the login POST as a stable fact of a journey
    that never touched it — and every recording of every journey then carries the same three."""
    surface = await _project(db, tmp_path)
    _fakes(monkeypatch,
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 1}')],
                       [_seen("http://localhost:3000/api/login", method="POST", text='{"t": "x"}')]),
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 2}')],
                       [_seen("http://localhost:3000/api/login", method="POST", text='{"t": "y"}')]))

    res = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert res["ok"] is True, res
    assert [f["url_pattern"] for f in res["tests"]] == ["/api/clients"]


async def test_the_evidence_decides_which_list_a_fact_lands_on(db, tmp_path, monkeypatch):
    """`classify` is the split and nothing here second-guesses it: no model, no heuristic about what
    looks wrong, no severity. A 500 is on the short list because nobody ships a plan to return 500;
    a 200 is on the long one carrying no verdict at all."""
    surface = await _project(db, tmp_path)
    both = [_seen("http://localhost:3000/api/clients", text='{"id": 1}'),
            _seen("http://localhost:3000/api/report", status=500, text='{"error": "boom"}')]
    _fakes(monkeypatch, FakeBrowser(list(both)), FakeBrowser(list(both)))

    res = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert [f["url_pattern"] for f in res["tests"]] == ["/api/clients"]
    assert [f["url_pattern"] for f in res["attention"]] == ["/api/report"]


# --- the rules that matter -------------------------------------------------

async def test_a_run_that_observed_nothing_does_not_overwrite_one_that_did(db, tmp_path,
                                                                           monkeypatch):
    """The rule the whole store exists for. `RecordingStore.save` refuses the empty list and says
    so in its return value — a caller that ignores `Saved` reports the silent run as a recording,
    and the operator reads "ok" over a file that still holds yesterday's."""
    surface = await _project(db, tmp_path)
    _fakes(monkeypatch,
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 1}')]),
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 2}')]))
    first = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")
    assert first["ok"] is True and len(_stored("p1")["facts"]) == 1

    _fakes(monkeypatch, FakeBrowser([]), FakeBrowser([]))
    second = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert second["ok"] is False, second
    assert [f["url_pattern"] for f in _stored("p1")["facts"]] == ["/api/clients"]


async def test_the_two_kinds_of_empty_reach_the_caller_as_different_answers(db, tmp_path,
                                                                            monkeypatch):
    """`stable_across` returns a result rather than a list precisely so these stay apart: a run that
    produced no output at all did not observe the app being quiet — it did not observe. Two runs
    that both spoke and shared nothing DID observe, and "nothing here is safe to assert" is a real
    finding about a flow that behaves differently every time.

    Flattening both into "no facts" is the plausible wrong implementation, and it sends the operator
    to look at the product when the browser never reached it."""
    surface = await _project(db, tmp_path)
    _fakes(monkeypatch, FakeBrowser([]), FakeBrowser([]))
    silent = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    _fakes(monkeypatch,
           FakeBrowser([_seen("http://localhost:3000/api/a", text="{}")]),
           FakeBrowser([_seen("http://localhost:3000/api/b", text="{}")]))
    disagreed = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert silent["ok"] is False and disagreed["ok"] is False
    assert silent["error"] != disagreed["error"]
    assert "nothing was observed" in silent["error"]
    assert "in common" in disagreed["error"]


async def test_a_journey_that_could_not_be_driven_to_the_end_records_nothing(db, tmp_path,
                                                                             monkeypatch):
    """The hole `RecordingStore.save` names in its own docstring: emptiness is all it can see, so a
    run that observed HALF the flow writes a non-empty list straight over a better recording. Only
    the caller knows what the flow was supposed to do, and `run_journey` already told it — a drive
    that did not complete is `unverifiable`, and a prefix of a journey is not that journey."""
    surface = await _project(db, tmp_path)
    _fakes(monkeypatch,
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 1}')]),
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 2}')]))
    assert (await server._observe_core("p1", surface=surface,
                                       journey_name="pick-a-client"))["ok"] is True

    seen = [_seen("http://localhost:3000/api/half", text='{"id": 1}')]
    _fakes(monkeypatch,
           FakeBrowser(list(seen), click_ok=False), FakeBrowser(list(seen), click_ok=False))
    res = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert res["ok"] is False, res
    assert [f["url_pattern"] for f in _stored("p1")["facts"]] == ["/api/clients"]


async def test_a_refused_sign_in_is_refused_rather_than_recorded(db, tmp_path, monkeypatch):
    """`SignInRefused` is not best-effort anywhere else and must not become so here: recording the
    login page would write a real, non-empty, entirely wrong recording over the journey's."""
    from glyph.server import SignInRefused
    surface = await _project(db, tmp_path)
    _fakes(monkeypatch, FakeBrowser([], sign_in_ok=False), FakeBrowser([]))

    with pytest.raises(SignInRefused):
        await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert not os.path.exists(os.path.join(server.project_dir("p1"), "observe"))


async def test_an_unknown_journey_names_the_ones_that_exist(db, tmp_path, monkeypatch):
    """A named journey that does not exist is a typo, and running whichever one happened to be
    first would record the wrong flow under the right name."""
    surface = await _project(db, tmp_path)
    _fakes(monkeypatch)                       # a browser must not be built at all

    res = await server._observe_core("p1", surface=surface, journey_name="checkout")

    assert res["ok"] is False and "pick-a-client" in res["error"]


async def test_the_sign_ins_own_error_handshake_is_not_filed_against_the_journey(db, tmp_path,
                                                                                   monkeypatch):
    """The sign-in is not over when `_sign_in` RETURNS, so draining there does not end it.

    Measured against the live Acme stack: `_sign_in` comes back `{"ok": True, "url":
    ".../app/login"}` — still on the login page — and the page's unauthenticated bootstrap (a
    `page-error` "Request failed with status code 401", the console error beside it, and the `GET
    /api/me` 401 that caused both) is dispatched at the next await, which is the journey's first
    step. All three then agree across the two runs, survive the intersection, and two of them land
    on the ATTENTION list: the short list a person reads, describing a login page this journey never
    visits."""
    surface = await _project(db, tmp_path)
    late = [_seen(LOGIN, status=0, kind="page-error", method="", resource_type="",
                  text="Request failed with status code 401"),
            _seen("http://localhost:3000/api/me", status=401,
                  text='{"message": "Unauthenticated."}')]
    _fakes(monkeypatch,
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 1}')],
                       after_signin=list(late)),
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 2}')],
                       after_signin=list(late)))

    res = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert res["ok"] is True, res
    assert res["attention"] == [], res["attention"]
    assert [f["url_pattern"] for f in res["tests"]] == ["/api/clients"]


async def test_what_the_app_did_after_the_sign_in_is_still_the_journeys(db, tmp_path, monkeypatch):
    """The other half, and the reason the boundary is "has the browser left the sign-in page" rather
    than "has the network gone quiet". Waiting for quiet would take the app's own landing traffic
    out of the recording too — and that traffic is where the measured `GET /companies/{}/null` 404
    lives, which is the most valuable thing this feature has yet produced."""
    surface = await _project(db, tmp_path)
    landing = [_seen("http://localhost:3000/companies/48/null", status=404,
                     resource_type="image")]
    _fakes(monkeypatch,
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 1}')],
                       on_landing=list(landing)),
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 2}')],
                       on_landing=list(landing)))

    res = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert res["ok"] is True, res
    assert [f["url_pattern"] for f in res["attention"]] == ["/companies/{}/null"]


async def test_a_sign_in_that_has_already_landed_is_not_waited_on(db, tmp_path, monkeypatch):
    """A server-rendered sign-in POSTs and redirects before `_sign_in` returns, so by then the
    browser has already left the form's page and there is nothing to wait for.

    The page to compare against is therefore the one the credential was TYPED INTO, not the one
    `sign_in` happened to end on: comparing against the latter asks "has the URL changed since the
    URL it currently is", which is never true, and every observation run pays the whole timeout
    twice for an app that did nothing wrong."""
    surface = await _project(db, tmp_path)
    made = _fakes(monkeypatch,
                  FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 1}')],
                              starts_landed=True),
                  FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 2}')],
                              starts_landed=True))

    res = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert res["ok"] is True, res
    assert [b.url_polls for b in made] == [1, 1]


async def test_an_app_that_never_leaves_the_sign_in_page_still_records(db, tmp_path, monkeypatch):
    """The bound, and the only thing the bound is for. An app that signs in by swapping the page's
    content in place never changes its URL, so the one thing this wait is watching for never
    happens. Unbounded that is not a slow run, it is an observation run that never returns — inside
    a capability that has no other deadline to save it — and the operator sees a Steward shift
    sitting on a journey forever.

    Bounded, it degrades to exactly the old boundary: drain where we would have drained anyway, and
    record."""
    monkeypatch.setattr(server, "_LEFT_SIGN_IN_TIMEOUT", 0.3)
    surface = await _project(db, tmp_path)
    made = _fakes(monkeypatch,
                  FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 1}')],
                              leaves_after=10 ** 6),
                  FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 2}')],
                              leaves_after=10 ** 6))

    res = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert res["ok"] is True, res
    assert [f["url_pattern"] for f in res["tests"]] == ["/api/clients"]
    assert all(b.url_polls < FakeBrowser.RUNAWAY for b in made), [b.url_polls for b in made]


async def test_the_journey_names_the_account_it_is_driven_as(db, tmp_path, monkeypatch):
    """A journey's `as:` overrides the surface's account, exactly as `_journey_run_all` reads it
    (server.py, `account = j.account or surface.account`). Observing the same flow as a different
    person than the run that judged it records somebody else's app."""
    surface = await _project(db, tmp_path, account="visitor")
    made = _fakes(monkeypatch,
                  FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 1}')]),
                  FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 2}')]))

    res = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert res["ok"] is True, res
    assert [b.signed_in_as for b in made] == ["dev-admin", "dev-admin"]


async def test_a_journey_name_that_is_not_a_filename_is_refused_before_a_browser_is_built(
        db, tmp_path, monkeypatch):
    """`RecordingStore.path_for` raises on a name with a separator in it, and the cheapest place to
    learn that is before two browser runs have been paid for — a `ValueError` out of `save` at the
    end is both an HTTP 500 and half a minute of wasted driving."""
    surface = await _project(db, tmp_path)
    _journey_file(str(tmp_path), name="../escape")
    _fakes(monkeypatch)                       # a browser must not be built at all

    res = await server._observe_core("p1", surface=surface, journey_name="../escape")

    assert res["ok"] is False and res["code"] == "no-journey", res


async def test_every_refusal_answers_with_its_own_code(db, tmp_path, monkeypatch):
    """`code` is the contract a caller branches on; `error` is prose for a person and may be
    reworded freely. `_journeys_core`'s docstring records what telling these apart by the shape of
    `error` already cost once here — so the four are asserted as the four they are."""
    surface = await _project(db, tmp_path)
    codes = {}

    _fakes(monkeypatch)
    codes["unknown"] = (await server._observe_core("p1", surface=surface,
                                                   journey_name="checkout"))["code"]

    _fakes(monkeypatch,
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 1}')]),
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 2}')]))
    codes["wrote"] = (await server._observe_core("p1", surface=surface,
                                                 journey_name="pick-a-client"))["code"]

    seen = [_seen("http://localhost:3000/api/half", text='{"id": 1}')]
    _fakes(monkeypatch,
           FakeBrowser(list(seen), click_ok=False), FakeBrowser(list(seen), click_ok=False))
    codes["prefix"] = (await server._observe_core("p1", surface=surface,
                                                  journey_name="pick-a-client"))["code"]

    _fakes(monkeypatch, FakeBrowser([]), FakeBrowser([]))
    codes["nothing"] = (await server._observe_core("p1", surface=surface,
                                                   journey_name="pick-a-client"))["code"]

    assert codes == {"unknown": "no-journey", "wrote": "recorded",
                     "prefix": "journey-did-not-complete", "nothing": "not-recorded"}


# --- the endpoint ----------------------------------------------------------

def _api_project(client, root: str) -> str:
    pid = client.post("/api/projects", json={"name": "P", "root_dir": root}).json()["id"]
    client.put(f"/api/projects/{pid}/surfaces", json={
        "surfaces": [{"name": "app", "url": "http://localhost:3000"},
                     {"name": "admin", "url": "http://localhost:3001"}],
        "accounts": [{"name": "internal-admin", "username": "u", "password": "p",
                      "sign_in_url": "http://localhost:3001/login"}]})
    return pid


def test_the_endpoint_refuses_without_a_surface(tmp_path, monkeypatch):
    """HTTP 200 with an error the operator can act on, like every other capability here — never a
    500, and never `_surface_for` bypassed by reading `preview_url` directly."""
    async def _never(*_a, **_kw):
        raise AssertionError("must not drive a browser without a surface")

    monkeypatch.setattr(server, "_observe_core", _never)
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "P", "root_dir": str(tmp_path)}).json()["id"]
        res = client.post(f"/api/projects/{pid}/observe/run?journey=flow")
        assert res.status_code == 200
        assert res.json()["ok"] is False and "Dev env" in res.json()["error"]


def test_the_endpoint_runs_against_the_surface_it_was_named(tmp_path, monkeypatch):
    """Rejects an implementation that always takes `_surface_for("")`'s first surface."""
    seen = {}

    async def _capture(project_id, *, surface, journey_name):
        seen["url"], seen["journey"] = surface.url, journey_name
        return {"ok": True, "tests": [], "attention": []}

    monkeypatch.setattr(server, "_observe_core", _capture)
    with TestClient(app) as client:
        pid = _api_project(client, str(tmp_path))
        res = client.post(f"/api/projects/{pid}/observe/run?journey=flow&surface_name=admin").json()
        assert res["ok"] is True
        assert seen == {"url": "http://localhost:3001", "journey": "flow"}


def test_the_endpoint_reports_a_refused_sign_in_as_an_error(tmp_path, monkeypatch):
    """The refusal reaches the operator naming the surface, and never a credential."""
    async def _refuse(project_id, *, surface, journey_name):
        raise server.SignInRefused("no password field appeared")

    monkeypatch.setattr(server, "_observe_core", _refuse)
    with TestClient(app) as client:
        pid = _api_project(client, str(tmp_path))
        res = client.post(f"/api/projects/{pid}/observe/run?journey=flow")
        assert res.status_code == 200
        body = res.json()
        assert body["ok"] is False and "app" in body["error"]


def test_the_endpoint_observes_what_the_journeys_switch_points_at(tmp_path, monkeypatch):
    """The switch is what keeps the button, the shift and the recorder off three different apps.
    `journeys/run` and `_autopilot_journey_refill` both resolve `surface_name` through it and both
    apply `_journey_surface`; a recorder that reads neither observes the FIRST surface as whoever
    that one signs in as, and writes it under the right journey's name.

    An explicitly named surface still wins — a person naming one is answering the same question the
    switch answers — while the switch's account still applies, because it is the account the run
    being recorded is judged as."""
    seen = {}

    async def _capture(project_id, *, surface, journey_name):
        seen["url"], seen["account"] = surface.url, surface.account
        return {"ok": True, "code": "recorded", "tests": [], "attention": []}

    monkeypatch.setattr(server, "_observe_core", _capture)
    with TestClient(app) as client:
        pid = _api_project(client, str(tmp_path))
        cfg = client.put(f"/api/projects/{pid}/journeys",
                         json={"surface_name": "admin", "account": "internal-admin"}).json()
        assert cfg["ok"] is True, cfg

        assert client.post(f"/api/projects/{pid}/observe/run?journey=flow").json()["ok"] is True
        assert seen == {"url": "http://localhost:3001", "account": "internal-admin"}

        client.post(f"/api/projects/{pid}/observe/run?journey=flow&surface_name=app")
        assert seen == {"url": "http://localhost:3000", "account": "internal-admin"}


# --- what a recording puts on the board ------------------------------------
# The recorder's two lists used to end in a JSON file and nowhere else: the nine real defects it
# found against the live app sat there while the Improve board stayed empty. What a person has to
# LOOK AT is work, and work lives in one place here.


def _board(pid: str = "p1") -> list:
    from glyph.knowledge.improve import ProposalStore
    return ProposalStore(server.project_dir(pid)).load()


async def test_what_needs_a_person_reaches_the_board_as_work(db, tmp_path, monkeypatch):
    """The measured finding, end to end: the app asks for a logo file literally named `null`, twice,
    and a person now finds it on the board instead of in a file nothing reads.

    `area` is asserted because an empty one is not cosmetic: `dispatch_fix_run` refuses a subjective
    proposal without one (dispatch.py:208) and parks it as `needs_manual`, so a finding filed
    without an area can never be worked by anything but a human reading the ledger by hand."""
    surface = await _project(db, tmp_path)
    landing = [_seen("http://localhost:3000/companies/48/null", status=404, resource_type="image")]
    _fakes(monkeypatch,
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 1}')],
                       on_landing=list(landing)),
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 2}')],
                       on_landing=list(landing)))

    res = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert res["ok"] is True, res
    board = _board()
    assert [(p.category, p.source.get("audit_kind")) for p in board] == [("health", "observed")]
    assert board[0].area == "/companies/{}/null"
    assert board[0].tier == "subjective" and board[0].status == "proposed"
    assert "/companies/{}/null" in board[0].title


async def test_a_behaviour_to_pin_is_never_filed_as_something_to_fix(db, tmp_path, monkeypatch):
    """The long list is bulk-acceptable precisely because accepting it decides nothing. Filing it as
    work puts every 200 the app served on the board, which is how a board stops being read."""
    surface = await _project(db, tmp_path)
    _fakes(monkeypatch,
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 1}')]),
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 2}')]))

    res = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert res["tests"] and res["attention"] == []
    assert _board() == []


async def test_a_run_that_recorded_nothing_leaves_the_observed_findings_alone(db, tmp_path,
                                                                              monkeypatch):
    """`replace_audit_kind(kind, [])` DELETES that kind's proposed findings, so a run that observed
    nothing must not be allowed to write — the same rule `should_write` keeps for journeys and
    `any_loaded` for the audit. The distinction is already carried (`Saved`, `StableResult`); the
    only way to get this wrong is to re-derive it from the length of a list."""
    surface = await _project(db, tmp_path)
    landing = [_seen("http://localhost:3000/companies/48/null", status=404, resource_type="image")]
    _fakes(monkeypatch,
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 1}')],
                       on_landing=list(landing)),
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 2}')],
                       on_landing=list(landing)))
    assert (await server._observe_core("p1", surface=surface,
                                       journey_name="pick-a-client"))["ok"] is True
    assert len(_board()) == 1

    _fakes(monkeypatch, FakeBrowser([]), FakeBrowser([]))
    second = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert second["ok"] is False and second["code"] == "not-recorded", second
    assert [p.area for p in _board()] == ["/companies/{}/null"]


async def test_a_journey_that_could_not_be_driven_to_the_end_leaves_the_board_alone(
        db, tmp_path, monkeypatch):
    """The other half of the same rule, on the path that never reaches `save` at all: what a broken
    drive observed is a PREFIX, and half a flow is not evidence that the rest of it is now clean."""
    surface = await _project(db, tmp_path)
    landing = [_seen("http://localhost:3000/companies/48/null", status=404, resource_type="image")]
    _fakes(monkeypatch,
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 1}')],
                       on_landing=list(landing)),
           FakeBrowser([_seen("http://localhost:3000/api/clients", text='{"id": 2}')],
                       on_landing=list(landing)))
    assert (await server._observe_core("p1", surface=surface,
                                       journey_name="pick-a-client"))["ok"] is True

    half = [_seen("http://localhost:3000/api/half", text='{"id": 1}')]
    _fakes(monkeypatch,
           FakeBrowser(list(half), click_ok=False), FakeBrowser(list(half), click_ok=False))
    res = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert res["ok"] is False and res["code"] == "journey-did-not-complete", res
    assert [p.area for p in _board()] == ["/companies/{}/null"]


async def test_recording_one_journey_does_not_drop_what_another_one_observed(db, tmp_path,
                                                                             monkeypatch):
    """`replace_audit_kind` replaces the WHOLE kind, and a recording is made one journey at a time —
    so filing only the journey just driven deletes every other journey's findings, silently, on a
    button nobody would expect to do that.

    The board is a projection of the recordings on disk: what the other journey observed is still
    recorded, so it is still filed."""
    surface = await _project(db, tmp_path)
    with open(os.path.join(str(tmp_path), ".glyph", "journeys", "checkout.yaml"), "w",
              encoding="utf-8") as fh:
        fh.write("name: checkout\nas: dev-admin\nsteps:\n  - click: \"Danske Spil A/S\"\n")

    broken = [_seen("http://localhost:3000/api/report", status=500, text='{"error": "boom"}')]
    _fakes(monkeypatch, FakeBrowser(list(broken)), FakeBrowser(list(broken)))
    assert (await server._observe_core("p1", surface=surface,
                                       journey_name="pick-a-client"))["ok"] is True
    assert [p.area for p in _board()] == ["/api/report"]

    clean = [_seen("http://localhost:3000/api/clients", text='{"id": 1}')]
    _fakes(monkeypatch, FakeBrowser(list(clean)), FakeBrowser(list(clean)))
    res = await server._observe_core("p1", surface=surface, journey_name="checkout")

    assert res["ok"] is True and res["attention"] == [], res
    assert [p.area for p in _board()] == ["/api/report"]


async def test_a_defect_the_app_has_stopped_producing_leaves_the_board(db, tmp_path, monkeypatch):
    """The refresh half, and why filing through `replace_audit_kind` rather than adding: a recording
    that no longer contains the 500 is evidence the 500 is gone, and a board that only ever grows is
    one nobody trusts."""
    surface = await _project(db, tmp_path)
    broken = [_seen("http://localhost:3000/api/report", status=500, text='{"error": "boom"}')]
    _fakes(monkeypatch, FakeBrowser(list(broken)), FakeBrowser(list(broken)))
    assert (await server._observe_core("p1", surface=surface,
                                       journey_name="pick-a-client"))["ok"] is True
    assert len(_board()) == 1

    fixed = [_seen("http://localhost:3000/api/report", status=200, text='{"rows": 3}')]
    _fakes(monkeypatch, FakeBrowser(list(fixed)), FakeBrowser(list(fixed)))
    res = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert res["ok"] is True and res["attention"] == [], res
    assert _board() == []


async def test_a_fix_already_in_flight_is_not_replaced_by_a_re_recording(db, tmp_path, monkeypatch):
    """`replace_audit_kind` keeps everything that is not `proposed`, and this is what that is for: a
    second recording while a fix is running must not clobber the row that holds the fix's own
    bookkeeping, nor re-file the same finding beside it."""
    from glyph.knowledge.improve import ProposalStore
    surface = await _project(db, tmp_path)
    broken = [_seen("http://localhost:3000/api/report", status=500, text='{"error": "boom"}')]
    _fakes(monkeypatch, FakeBrowser(list(broken)), FakeBrowser(list(broken)))
    assert (await server._observe_core("p1", surface=surface,
                                       journey_name="pick-a-client"))["ok"] is True
    store = ProposalStore(server.project_dir("p1"))
    store.update(_board()[0].id, status="in_progress", source={"branch": "improve/x"})

    _fakes(monkeypatch, FakeBrowser(list(broken)), FakeBrowser(list(broken)))
    assert (await server._observe_core("p1", surface=surface,
                                       journey_name="pick-a-client"))["ok"] is True

    board = _board()
    assert [(p.status, p.source.get("branch")) for p in board] == [("in_progress", "improve/x")]


def test_the_endpoint_hands_back_the_board_it_just_filed(tmp_path, monkeypatch):
    """The screen has to show what the run produced, and the run's own answer is two fact lists —
    the work it filed is on the ledger. `journeys_run` hands the board back for the same reason: a
    panel that re-fetched it separately shows the board from before the run about half the time.

    Dismissed proposals stay off it, exactly as everywhere else: a person has said no to those."""
    from glyph.knowledge.improve import Proposal, ProposalStore

    async def _recorded(project_id, *, surface, journey_name):
        ProposalStore(server.project_dir(project_id)).save([
            Proposal(id="a", category="health", area="/x", title="t", rationale="r",
                     planned_change="c", tier="subjective", source={"audit_kind": "observed"},
                     est_risk="med", status="proposed"),
            Proposal(id="b", category="health", area="/y", title="t2", rationale="r",
                     planned_change="c", tier="subjective", source={"audit_kind": "observed"},
                     est_risk="med", status="dismissed")])
        return {"ok": True, "code": "recorded", "reason": "1 behaviours happened in both runs",
                "tests": [], "attention": []}

    monkeypatch.setattr(server, "_observe_core", _recorded)
    with TestClient(app) as client:
        pid = _api_project(client, str(tmp_path))
        body = client.post(f"/api/projects/{pid}/observe/run?journey=flow").json()

        assert body["ok"] is True, body
        assert [p["id"] for p in body["proposals"]] == ["a"]


def test_a_run_that_wrote_nothing_does_not_hand_back_a_board(tmp_path, monkeypatch):
    """A refusal must not carry a `proposals` key at all: a panel that sets its board from whatever
    came back would replace the board with the ledger read AFTER a run that deliberately changed
    nothing — indistinguishable, on screen, from a run that cleared it."""
    async def _refused(project_id, *, surface, journey_name):
        return {"ok": False, "code": "not-recorded",
                "error": "neither run produced any output at all",
                "tests": [], "attention": []}

    monkeypatch.setattr(server, "_observe_core", _refused)
    with TestClient(app) as client:
        pid = _api_project(client, str(tmp_path))
        body = client.post(f"/api/projects/{pid}/observe/run?journey=flow").json()

        assert body["ok"] is False and "proposals" not in body, body


# --- which repository a recording's findings belong to ----------------------
# `part` is the repository a fix gets branched, built and gated in. A board built from every
# recording therefore cannot take it from the run that happened to refresh the board last.

async def _two_part_project(db, tmp_path) -> tuple[Surface, Surface]:
    """A solution with two repositories, each with a surface of its own — the shape
    `_preview_part_name` exists for. Both URLs are the same fake app on purpose: what is measured
    below is which REPOSITORY a finding is filed against, not which app answered."""
    server.app.state.db = db
    await db.create_project("p1", "P", root_dir=str(tmp_path))
    front = Surface(name="app", url="http://localhost:3000/app", part="frontend",
                    account="dev-admin")
    back = Surface(name="api", url="http://localhost:3000/app", part="backend",
                   account="dev-admin")
    await db.set_project_surfaces("p1", dump(
        [front, back],
        [Account(name="dev-admin", username="u", password="p",
                 sign_in_url="http://localhost:3000/app")]))
    _journey_file(str(tmp_path))
    with open(os.path.join(str(tmp_path), ".glyph", "journeys", "checkout.yaml"), "w",
              encoding="utf-8") as fh:
        fh.write("name: checkout\nas: dev-admin\nsteps:\n  - click: \"Danske Spil A/S\"\n")
    return front, back


async def test_recording_one_journey_does_not_relabel_what_another_one_observed(db, tmp_path,
                                                                                monkeypatch):
    """The board is rebuilt from every recording, so a part taken from the surface THIS run used is
    stamped on every other journey's findings too — the frontend's 500 silently becomes the
    backend's, and `dispatch_fix_run` then branches, edits and gates a repository that does not
    contain the defect. The part belongs to the recording that observed it."""
    front, back = await _two_part_project(db, tmp_path)
    broken = [_seen("http://localhost:3000/api/report", status=500, text='{"error": "boom"}')]
    _fakes(monkeypatch, FakeBrowser(list(broken)), FakeBrowser(list(broken)))
    assert (await server._observe_core("p1", surface=front,
                                       journey_name="pick-a-client"))["ok"] is True
    assert [(p.area, p.part) for p in _board()] == [("/api/report", "frontend")]

    clean = [_seen("http://localhost:3000/api/clients", text='{"id": 1}')]
    _fakes(monkeypatch, FakeBrowser(list(clean)), FakeBrowser(list(clean)))
    assert (await server._observe_core("p1", surface=back,
                                       journey_name="checkout"))["ok"] is True

    assert [(p.area, p.part) for p in _board()] == [("/api/report", "frontend")]


async def test_two_journeys_against_two_repositories_file_against_their_own(db, tmp_path,
                                                                            monkeypatch):
    """The other direction, and what rules out remembering ONE part for the whole board: the api
    journey's own defect belongs to the api's repository at the same moment the app journey's
    belongs to the app's."""
    front, back = await _two_part_project(db, tmp_path)
    broken = [_seen("http://localhost:3000/api/report", status=500, text='{"error": "boom"}')]
    _fakes(monkeypatch, FakeBrowser(list(broken)), FakeBrowser(list(broken)))
    assert (await server._observe_core("p1", surface=front,
                                       journey_name="pick-a-client"))["ok"] is True

    other = [_seen("http://localhost:3000/api/invoice", status=500, text='{"error": "boom"}')]
    _fakes(monkeypatch, FakeBrowser(list(other)), FakeBrowser(list(other)))
    assert (await server._observe_core("p1", surface=back,
                                       journey_name="checkout"))["ok"] is True

    assert sorted((p.area, p.part) for p in _board()) == [("/api/invoice", "backend"),
                                                          ("/api/report", "frontend")]


async def test_a_recording_that_never_said_which_repository_is_not_given_this_runs(db, tmp_path,
                                                                                   monkeypatch):
    """A recording written before the part was stored says nothing about which repository it was
    driven against, and the honest answer is the project's own guess — not "whichever surface the
    person happened to record next". Here nothing can be inferred, so the card carries no part and
    `dispatch_fix_run` refuses it loudly, which is the behaviour a wrong part hides."""
    front, back = await _two_part_project(db, tmp_path)
    legacy = os.path.join(server.project_dir("p1"), "observe")
    os.makedirs(legacy, exist_ok=True)
    with open(os.path.join(legacy, "pick-a-client.json"), "w", encoding="utf-8") as fh:
        json.dump({"facts": [{"method": "GET", "url_pattern": "/api/report", "status": 500,
                              "body_shape": "", "kind": "response", "seen_twice": True,
                              "resource_type": "xhr"}]}, fh)

    other = [_seen("http://localhost:3000/api/invoice", status=500, text='{"error": "boom"}')]
    _fakes(monkeypatch, FakeBrowser(list(other)), FakeBrowser(list(other)))
    assert (await server._observe_core("p1", surface=back,
                                       journey_name="checkout"))["ok"] is True

    assert sorted((p.area, p.part) for p in _board()) == [("/api/invoice", "backend"),
                                                          ("/api/report", "")]


async def test_a_stray_file_beside_the_recordings_does_not_cost_the_run(db, tmp_path, monkeypatch):
    """`<project_dir>/observe/` is a directory a person can drop a file into. The board is built by
    listing it and loading every name, and `load` REFUSES a name that is not a plain slug — so one
    stray file turns the whole recorder into an HTTP 500 raised AFTER two full browser runs through
    a real flow have been paid for, with every other recording left unfiled."""
    surface = await _project(db, tmp_path)
    observe = os.path.join(server.project_dir("p1"), "observe")
    os.makedirs(observe, exist_ok=True)
    for stray in ("my flow.json", ".hidden.json", "-x.json"):
        with open(os.path.join(observe, stray), "w", encoding="utf-8") as fh:
            fh.write('{"facts": []}')

    broken = [_seen("http://localhost:3000/api/report", status=500, text='{"error": "boom"}')]
    _fakes(monkeypatch, FakeBrowser(list(broken)), FakeBrowser(list(broken)))
    res = await server._observe_core("p1", surface=surface, journey_name="pick-a-client")

    assert res["ok"] is True, res
    assert [p.area for p in _board()] == ["/api/report"]


async def test_a_recording_that_never_said_falls_back_to_what_the_project_says(db, tmp_path,
                                                                               monkeypatch):
    """The fallback is the project's own inference — which repository holds the UI — and not the
    surface this run happened to be driven against. Dropping it entirely would leave every
    recording made before the part was stored with no repository at all, so `dispatch_fix_run`
    would park work that used to be dispatchable; taking it from the run brings the relabelling
    back through the side door, one recording at a time.

    Two REGISTERED parts, only one of which holds a UI, is the shape `_preview_part_name` can
    actually answer for. The journeys are written into the default part's root because that is
    where `_improve_root` resolves once a project has parts."""
    server.app.state.db = db
    api, web = tmp_path / "api", tmp_path / "web"
    (api / "app").mkdir(parents=True)
    (api / "app" / "main.py").write_text("x = 1", encoding="utf-8")
    (web / "src").mkdir(parents=True)
    for i in range(3):
        (web / "src" / f"c{i}.tsx").write_text("export {}", encoding="utf-8")
    await db.create_project("p1", "P", root_dir=str(tmp_path))
    back = Surface(name="api", url="http://localhost:3000/app", part="backend",
                   account="dev-admin")
    await db.set_project_surfaces("p1", dump(
        [back], [Account(name="dev-admin", username="u", password="p",
                         sign_in_url="http://localhost:3000/app")]))
    await db.create_part("p1", "api", str(api))
    await db.create_part("p1", "web", str(web))
    root = await server._improve_root("p1")
    _journey_file(root, name="checkout")
    assert await server._preview_part_name("p1") == "web"

    legacy = os.path.join(server.project_dir("p1"), "observe")
    os.makedirs(legacy, exist_ok=True)
    with open(os.path.join(legacy, "pick-a-client.json"), "w", encoding="utf-8") as fh:
        json.dump({"facts": [{"method": "GET", "url_pattern": "/api/report", "status": 500,
                              "body_shape": "", "kind": "response", "seen_twice": True,
                              "resource_type": "xhr"}]}, fh)

    other = [_seen("http://localhost:3000/api/invoice", status=500, text='{"error": "boom"}')]
    _fakes(monkeypatch, FakeBrowser(list(other)), FakeBrowser(list(other)))
    res = await server._observe_core("p1", surface=back, journey_name="checkout")
    assert res["ok"] is True, res

    assert sorted((p.area, p.part) for p in _board()) == [("/api/invoice", "backend"),
                                                          ("/api/report", "web")]
