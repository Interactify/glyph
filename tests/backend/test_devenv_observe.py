"""Observing a URL is a fact; deriving one is a guess (spec §3.2). These cases are the real banners
of real dev servers, captured through a real pane — see `test_devenv_tmux.py` for the two that run
against tmux itself."""
import pytest

from glyph.devenv.observe import find_url


@pytest.mark.parametrize("pane,expected", [
    # python -m http.server — captured verbatim from a real tmux pane. The closing paren must not
    # be swallowed into the URL.
    ("Serving HTTP on 127.0.0.1 port 8931 (http://127.0.0.1:8931/) ...", "http://127.0.0.1:8931/"),
    # Vite, as it arrives after tmux strips its colour codes.
    ("\n  VITE v5.4.2  ready in 312 ms\n\n  ➜  Local:   http://localhost:5273/\n"
     "  ➜  Network: use --host to expose\n", "http://localhost:5273/"),
    # Next.js prints Local before Network; the LAN address must never win.
    ("- Local:        http://localhost:3000\n- Network:      http://192.168.1.5:3000\n",
     "http://localhost:3000"),
    ("Starting development server at http://127.0.0.1:8000/", "http://127.0.0.1:8000/"),
    ("  Local:   http://localhost:4321/blog/", "http://localhost:4321/blog/"),
    ("see http://localhost:3000.", "http://localhost:3000"),      # sentence punctuation
    ("serving at http://[::1]:8080/", "http://[::1]:8080/"),
])
def test_the_url_a_dev_server_printed_is_read_back_exactly(pane, expected):
    assert find_url(pane) == expected


@pytest.mark.parametrize("pane,expected", [
    ("INFO:     Uvicorn running on http://0.0.0.0:8000 (Press CTRL+C to quit)",
     "http://127.0.0.1:8000"),
    ("INFO Listening on http://[::]:3000", "http://[::1]:3000"),
])
def test_a_wildcard_bind_is_rewritten_to_loopback(pane, expected):
    """`0.0.0.0` names every interface, not a destination — it is not connectable on every platform.
    The server demonstrably listens on loopback too, so loopback is what gets stored."""
    assert find_url(pane) == expected


@pytest.mark.parametrize("pane", [
    "",
    "nothing to see here",
    "Network: http://192.168.1.5:5173/",            # a LAN address is not where Glyph runs
    "Visit https://example.com for docs",           # somebody else's server
    "Debugger listening on ws://127.0.0.1:9229/8f",  # not http(s)
])
def test_a_pane_with_no_local_url_yields_nothing(pane):
    assert find_url(pane) == ""


# --- Fix round 1: leftmost-loopback-wins is not the same as "the app announcing itself". ---

def test_a_proxy_target_line_printed_before_the_real_banner_does_not_win():
    """webpack-dev-server / http-proxy-middleware log their proxy target at setup, before the
    compiled banner. That target is loopback-hosted and comes first in the pane -- exactly the
    shape the old leftmost-match implementation got wrong."""
    pane = ("Proxy created: /api  ->  target: http://localhost:8080\n\n"
            "  VITE v5.4.2  ready in 312 ms\n\n"
            "  ➜  Local:   http://localhost:5273/\n"
            "  ➜  Network: use --host to expose\n")
    assert find_url(pane) == "http://localhost:5273/"


def test_a_dead_banner_left_above_by_a_restart_does_not_win():
    """Watch-mode crash-and-restart leaves the old banner sitting above the new one in the same
    visible pane. The new banner -- lower in the text -- is the one still running."""
    pane = ("  ➜  Local:   http://localhost:5174/\n"
            "(rebuilding)\n\n"
            "  VITE v5.4.3  ready in 210 ms\n\n"
            "  ➜  Local:   http://localhost:5273/\n"
            "  ➜  Network: use --host to expose\n")
    assert find_url(pane) == "http://localhost:5273/"


def test_a_debugger_endpoint_printed_before_the_banner_does_not_win():
    """Node's inspector prints its own loopback URLs (a ws:// listen line, and separately an
    http(s) endpoint for attaching a debugger UI) ahead of the app's own readiness line. Neither
    reads as the app announcing itself."""
    pane = ("Debugger listening on ws://127.0.0.1:9229/33dd6bce-93f4-4a67-8f0e-1c9a2f6d5b7a\n"
            "For help, see: https://nodejs.org/en/docs/inspector\n"
            "Open chrome://inspect or visit http://localhost:9229/json/list to attach\n\n"
            "  ➜  Local:   http://localhost:5273/\n")
    assert find_url(pane) == "http://localhost:5273/"


def test_two_real_banners_in_one_pane_the_later_one_wins():
    """A monorepo running two services under `concurrently` can print two genuine readiness lines
    in the same window. There is no way to know which service Glyph's caller actually started, so
    this resolves it the same way as a restart: the one still being printed last."""
    pane = ("[api] Server listening on http://localhost:4000/\n"
            "[web] ➜  Local:   http://localhost:5273/\n")
    assert find_url(pane) == "http://localhost:5273/"


def test_two_bare_mentions_with_no_readiness_line_report_nothing():
    """Neither line here reads as the app announcing itself, so there is no ordering signal and the
    fallback is the only thing left to decide with. With TWO candidates and nothing to choose
    between them, "" is the honest answer -- returning the first (the leftmost-wins heuristic Fix
    round 1 removed) would report a tooling link over the real app just as easily as the reverse.
    This is the reviewer's own reproduction: a Swagger link printed ahead of the app's own bare
    mention, neither carrying a readiness word."""
    pane = ("[dev:api] Swagger UI: http://localhost:4000/docs\n"
            "[dev:web] see http://localhost:5273/ once it builds\n")
    assert find_url(pane) == ""


# --- Fix round 2: the user opening the app is on a DIFFERENT machine than the Glyph server; ---
# --- loopback is useless to them. find_url's contract is unchanged; find_network_url is new. ---

from glyph.devenv.observe import find_network_url


def test_a_vite_banner_with_both_lines_keeps_local_for_find_url_and_surfaces_network_separately():
    pane = "  ➜  Local:   http://localhost:5273/\n  ➜  Network: http://192.168.1.5:5273/\n"
    assert find_url(pane) == "http://localhost:5273/"
    assert find_network_url(pane) == "http://192.168.1.5:5273/"


def test_a_loopback_only_banner_yields_no_network_url():
    """Guards specifically against `_PRIVATE_HOST` ever absorbing a loopback host -- that is the one
    mutation that flips this "" to a URL, since nothing else about this pane satisfies the
    private-range allow-list. Paired with the `find_url` assertion on the same text so "empty" is
    shown to mean "the server is loopback-bound," not merely "this module recognised nothing at
    all": find_url DOES find a value here, find_network_url legitimately does not."""
    pane = "  ➜  Local:   http://localhost:5273/\n"
    assert find_url(pane) == "http://localhost:5273/"
    assert find_network_url(pane) == ""


def test_a_lan_address_on_a_non_readiness_line_does_not_qualify_for_the_network_accessor():
    """Same discipline as find_url's loopback case: a LAN address mentioned in passing (a proxy
    target, here) is not the server announcing where it can be reached."""
    pane = ("Proxy created: /api  ->  target: http://192.168.1.5:8080\n\n"
            "  ➜  Local:   http://localhost:5273/\n")
    assert find_network_url(pane) == ""


def test_a_public_domain_is_rejected_by_the_host_allow_list_itself():
    """The original version of this test used "Visit https://example.com for docs" -- a line with no
    readiness/`network` word at all, so it was rejected by the readiness gate before the host
    allow-list was ever consulted, and could not tell you the allow-list itself rejects a public
    domain. Both lines below DO satisfy their readiness gate ("Local"/"running"), isolating the
    allow-list: this breaks only if `_URL` or `_PRIVATE_HOST` were ever loosened to accept an
    arbitrary hostname instead of the fixed loopback list / RFC 1918 ranges."""
    assert find_url("Local: https://example.com is where the docs live\n") == ""
    assert find_network_url("Server running at https://example.com\n") == ""


# --- Fix round 3: the host alternatives had no RIGHT-side boundary. re.search accepted a host ---
# --- that was merely a PREFIX of the real one, silently fabricating a shorter, different URL. ---

@pytest.mark.parametrize("pane", [
    "➜  Network: http://192.168.1.5.evil.com:5273/\n",   # public DNS name, not a private address
    "➜  Network: http://10.0.0.1.attacker.net:5273/\n",  # ditto
    "➜  Network: http://10.0.0.1234:5273/\n",             # malformed last octet, honestly printed
    "➜  Network: http://foo.localhost:5273/\n",           # RFC 6761 loopback-equivalent, not mDNS
    "➜  Network: http://foo.local.evil.com:5273/\n",      # public domain merely suffixed .local-ish
])
def test_a_private_looking_prefix_of_a_longer_different_host_is_rejected_outright(pane):
    """Before anchoring, each of these stopped matching at the private-looking prefix and reported
    it as though the server had printed exactly that: `192.168.1.5.evil.com` (a public DNS name)
    became `http://192.168.1.5` -- a real, generic, WRONG LAN address that could be a stranger's
    router. `10.0.0.1234` (a malformed value, but the one honestly printed) became
    `http://10.0.0.123` -- a value never printed anywhere. The fix must reject the whole match, not
    merely trim it back to something shorter and still wrong."""
    assert find_network_url(pane) == ""


@pytest.mark.parametrize("pane", [
    "Local:   http://localhost.evil.com:5273/\n",     # public domain, loopback-looking label only
    "Local:   http://127.0.0.1.evil.com:5273/\n",      # ditto
    "Local:   http://localhost.attacker.io/app\n",     # ditto, with a path
    "Local:   http://127.0.0.13:5273/\n",              # a real, ordinary loopback bind -- not .1
    "Local:   http://localhosts:5273/\n",              # a different, unrelated hostname
    "ready at http://[::1].evil.com:5273/\n",          # bracketed IPv6 host needs the same guard
])
def test_find_url_shares_the_same_fix_the_host_it_reports_was_actually_printed(pane):
    """find_url had the identical unanchored-host bug. `127.0.0.13` is not contrived -- it is an
    ordinary loopback bind address, just not exactly `127.0.0.1` -- and it was silently rewritten to
    `http://127.0.0.1`, a different host, with its port dropped in the process because the optional
    port group never got a chance to run once the host match had already ended early. Every case
    here is either a public domain wearing a loopback-looking label, or a real address the fixed
    host list was never meant to recognise; the fix must make none of them match anything at all."""
    assert find_url(pane) == ""


def test_the_boundary_fix_does_not_reject_ordinary_urls():
    """The other side of the same change: legitimate URLs whose host is followed immediately by a
    port, a path, a closing delimiter, or nothing at all (end of line) must keep matching exactly as
    before. Each case here exercises one of the terminators the boundary is required to accept."""
    # closing paren -- python -m http.server's exact banner shape
    assert find_url("Serving HTTP on 127.0.0.1 port 8931 (http://127.0.0.1:8931/) ...") == \
        "http://127.0.0.1:8931/"
    # host directly followed by a port
    assert find_url("Local: http://localhost:5273/\n") == "http://localhost:5273/"
    # host with no port and no path at all -- end of line terminates it
    assert find_url("Local: http://localhost\n") == "http://localhost"
    # a path, then a sentence-final period followed by more prose
    assert find_url("see http://localhost:4321/docs. more text\n") == "http://localhost:4321/docs"
    # bracketed IPv6 loopback, host directly followed by a port
    assert find_url("ready at http://[::1]:5273/\n") == "http://[::1]:5273/"
    # a private-range host on a Network: line, directly followed by a port -- still accepted
    assert find_network_url("➜  Network: http://192.168.1.5:5273/\n") == "http://192.168.1.5:5273/"


from glyph.devenv.observe import adopt_preview_url


async def test_an_observed_url_fills_an_empty_field(db):
    await db.create_project("p1", "P")
    res = await adopt_preview_url(db, "p1", "http://localhost:5273/")
    assert res["written"] is True and res["url"] == "http://localhost:5273/"
    assert (await db.get_project("p1"))["preview_url"] == "http://localhost:5273/"


async def test_a_hand_entered_url_is_never_overwritten(db):
    """The field stays editable and the human's answer wins. Spec §3.2 step 3."""
    await db.create_project("p1", "P")
    await db.set_project_preview_url("p1", "http://localhost:9999")
    res = await adopt_preview_url(db, "p1", "http://localhost:5273/")
    assert res["written"] is False
    assert "already set" in res["reason"]
    assert (await db.get_project("p1"))["preview_url"] == "http://localhost:9999"


async def test_nothing_observed_means_nothing_written(db):
    """A URL that was never seen working is never written — an empty field is a well-behaved state
    everywhere, and a wrong one is not (spec §3.1)."""
    await db.create_project("p1", "P")
    res = await adopt_preview_url(db, "p1", "")
    assert res["written"] is False and res["url"] == ""
    assert (await db.get_project("p1"))["preview_url"] == ""


async def test_a_whitespace_only_stored_value_is_treated_as_empty(db):
    """`PATCH /api/projects/{id}` stores `preview_url.strip()` (`server.py:751-752`), but a row
    written before that, or by hand, can still hold blanks — and blanks are not a human's answer."""
    await db.create_project("p1", "P")
    await db.set_project_preview_url("p1", "   ")
    res = await adopt_preview_url(db, "p1", "http://localhost:5273/")
    assert res["written"] is True
    assert (await db.get_project("p1"))["preview_url"] == "http://localhost:5273/"


async def test_an_unknown_project_is_reported_rather_than_written_to(db):
    res = await adopt_preview_url(db, "nope", "http://localhost:5273/")
    assert res["written"] is False
    assert "no such project" in res["reason"]


async def test_a_whitespace_only_observation_is_not_an_observation(db):
    """The stored side has always been stripped; the incoming side was not, and that asymmetry was a
    trap. A blank string is truthy, so it would be written and then read back as proof of
    verifiability by `has_verification` (`improve/execute.py:212-216`) — the exact failure this
    function exists to prevent. `find_url` cannot return blanks today, which is why it survived
    review; the next caller is the one it would catch."""
    await db.create_project("p1", "P")
    res = await adopt_preview_url(db, "p1", "   ")
    assert res["written"] is False and res["url"] == ""
    assert (await db.get_project("p1"))["preview_url"] == ""


def test_two_urls_on_one_line_are_two_candidates_not_one():
    """The sole-candidate fallback counts CANDIDATES, so the count has to see every URL. Built with
    a per-line `search`, two URLs on one line collapsed into one candidate and the fallback fired on
    a pane that was plainly ambiguous — `forwarding A -> B` is an ordinary proxy-log shape
    (http-proxy-middleware, webpack-dev-server, vite), and it returned the forwarding SOURCE as
    though the app had announced it."""
    assert find_url("forwarding http://localhost:3000 -> http://localhost:8080\n") == ""
    # Still reports a genuinely lone bare mention, on a line that also holds no second URL.
    assert find_url("see http://localhost:5273/ when it comes up\n") == "http://localhost:5273/"
