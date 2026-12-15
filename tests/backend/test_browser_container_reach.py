"""What the container's browser cannot see from the host by itself — the dev server, /etc/hosts names,
project files and downloads — and how the tool reaches each one like the host would.

Fakes only: no Docker, no driver, no Chromium. Fake pages implement `is_closed()`, fake browsers
`is_connected()` (memory: fake-page-reads-as-closed).
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from glyph.tools import browser_container as bc
from glyph.tools.browser import FILES_ORIGIN, BrowserArgs, BrowserTool

OUTSIDE_MSG = "a file: address can only open a file inside the project folder"


# ---- /etc/hosts -----------------------------------------------------------------------------------

def test_expose_rules_keeps_loopback_and_hosts_names_and_skips_blocklists(tmp_path):
    hosts = tmp_path / "hosts"
    lines = [
        "# a comment",
        "127.0.0.1\tlocalhost",
        "255.255.255.255 broadcasthost",
        "::1 localhost other.test   # trailing comment",
        "0.0.0.0 ads.example",
        ":: tracker.example",
        "127.0.0.1 myapp.test api.myapp.test",
        "10.0.0.5 nas.lan",
        "127.0.0.1 myapp.test",                       # a duplicate
        "127.0.0.1 bad,name",                         # would split the rule list — dropped
        "",
    ]
    lines += [f"127.0.0.1 h{i}.test" for i in range(400)]
    hosts.write_text("\n".join(lines))
    rules = bc.expose_rules(str(hosts)).split(",")
    assert rules[0] == "<loopback>"
    names = rules[1:]
    assert names[:4] == ["other.test", "myapp.test", "api.myapp.test", "nas.lan"]
    for gone in ("localhost", "broadcasthost", "ads.example", "tracker.example", "bad", "name", "bad,name"):
        assert gone not in names
    assert len(names) == 200 and len(set(names)) == 200


def test_expose_rules_without_a_hosts_file_is_loopback_only(tmp_path):
    assert bc.expose_rules(str(tmp_path / "missing")) == "<loopback>"


async def test_the_connect_reads_the_hosts_file_at_connect_time(monkeypatch, tmp_path):
    # M6: behaviour, not source text — the rules the connect carries come from the hosts file as it
    # is WHEN the browser opens.
    hosts = tmp_path / "hosts"
    hosts.write_text("127.0.0.1 first.test\n")
    real = bc.expose_rules
    monkeypatch.setattr(bc, "expose_rules", lambda hosts_file=str(hosts): real(hosts_file))
    monkeypatch.setenv("GLYPH_AGENT_BROWSER", "auto")

    async def yes(timeout=1.5, *, probe=None):
        return True
    monkeypatch.setattr(bc, "answering", yes)
    connects: list = []

    class _Chromium:
        async def connect(self, endpoint, **kw):
            connects.append(kw["expose_network"])
            return _Browser()

    class _Pw:
        chromium = _Chromium()

    a = BrowserTool()
    a._pw = _Pw()
    await a._ensure_page()
    hosts.write_text("127.0.0.1 second.test\n")      # the person edits /etc/hosts
    b = BrowserTool()
    b._pw = _Pw()
    await b._ensure_page()
    assert connects == ["<loopback>,first.test", "<loopback>,second.test"]


# ---- project files through the files origin ------------------------------------------------------

class FakePage:
    def __init__(self):
        self.url = "about:blank"
        self.gone: list = []

    def is_closed(self):
        return False

    def on(self, *a, **k):
        pass

    async def goto(self, url, **kw):
        self.gone.append(url)
        self.url = url
        return type("R", (), {"status": 200})()

    async def wait_for_load_state(self, *a, **k):
        pass

    async def title(self):
        return "t"


def _tool(tmp_path, mode="container"):
    project = tmp_path / "project"
    (project / "site").mkdir(parents=True)
    (project / "site" / "index.html").write_text("<h1>hi</h1>")
    (project / "assets").mkdir()
    (project / "assets" / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (tmp_path / "secret.txt").write_text("outside")
    t = BrowserTool()
    t.base_dir = str(project)
    t.browser_mode = mode
    t._page = FakePage()

    async def read(offset=0):
        return {"ok": True, "text": "hi"}

    async def no_consent():
        return False
    t._read = read
    t._dismiss_consent = no_consent
    return t, project


def _parts(url: str):
    """(token, rest) of a files-origin address."""
    assert url.startswith(FILES_ORIGIN + "/"), url
    token, _, rest = url[len(FILES_ORIGIN) + 1:].partition("/")
    return token, rest


async def test_file_inside_the_project_opens_on_an_address_of_its_own(tmp_path):
    t, project = _tool(tmp_path)
    url = (project / "site" / "index.html").as_uri() + "#top"
    res = await t._navigate(BrowserArgs(action="navigate", url=url))
    assert res["ok"] is True
    token, rest = _parts(res["opened_as"])
    assert rest == "index.html#top" and len(token) >= 16
    assert t._page.gone == [res["opened_as"]]
    assert res["file"] == "site/index.html"
    again = await t._navigate(BrowserArgs(action="navigate", url=url))
    assert _parts(again["opened_as"])[0] != token          # a fresh capability per open


async def test_a_file_name_with_spaces_is_quoted(tmp_path):
    t, project = _tool(tmp_path)
    (project / "my page.html").write_text("x")
    res = await t._navigate(BrowserArgs(action="navigate", url=(project / "my page.html").as_uri()))
    assert _parts(res["opened_as"])[1] == "my%20page.html" and res["file"] == "my page.html"


async def test_file_outside_the_project_is_refused_as_before(tmp_path):
    t, _ = _tool(tmp_path)
    res = await t._navigate(BrowserArgs(action="navigate", url=(tmp_path / "secret.txt").as_uri()))
    assert res == {"ok": False, "url": (tmp_path / "secret.txt").as_uri(), "error": OUTSIDE_MSG}
    assert t._page.gone == []


async def test_a_hidden_file_is_not_opened(tmp_path):
    t, project = _tool(tmp_path)
    (project / ".env").write_text("SECRET=1")
    res = await t._navigate(BrowserArgs(action="navigate", url=(project / ".env").as_uri()))
    assert res["ok"] is False and "hidden" in res["error"] and t._page.gone == []


async def test_container_mode_without_a_project_refuses_file_pages(tmp_path):
    t, project = _tool(tmp_path)
    t.base_dir = None
    res = await t._navigate(BrowserArgs(action="navigate", url=(project / "site" / "index.html").as_uri()))
    assert res["ok"] is False
    assert res["error"] == ("this browser runs in a container and can open local files only inside "
                            "the project folder")
    assert t._page.gone == []


async def test_local_mode_file_pages_are_unchanged(tmp_path):
    t, project = _tool(tmp_path, mode="local")
    url = (project / "site" / "index.html").as_uri()
    res = await t._navigate(BrowserArgs(action="navigate", url=url))
    assert t._page.gone == [url]
    assert "opened_as" not in res and "file" not in res
    outside = await t._navigate(BrowserArgs(action="navigate", url=(tmp_path / "secret.txt").as_uri()))
    assert outside["error"] == OUTSIDE_MSG


class FakeRoute:
    """A request as Playwright's route hands it over: its URL, whether it navigates, and the frame
    (the page) that asked."""

    def __init__(self, url, frame_url="", navigation=False):
        frame = type("Frame", (), {"url": frame_url})()
        self.request = type("Req", (), {"url": url, "frame": frame,
                                        "is_navigation_request": lambda self_: navigation})()
        self.fulfilled: dict | None = None

    async def fulfill(self, **kw):
        self.fulfilled = kw


async def _open(t, path):
    res = await t._navigate(BrowserArgs(action="navigate", url=path.as_uri()))
    return res["opened_as"].split("#")[0].split("?")[0]


async def _load(t, url, page=None, navigation=False):
    route = FakeRoute(url, frame_url=page or "", navigation=navigation)
    await t._serve_project_file(route)
    return route.fulfilled


def _base(page_url):
    return page_url.rsplit("/", 1)[0]


async def test_the_page_loads_its_own_folder(tmp_path):
    t, project = _tool(tmp_path)
    (project / "site" / "style.css").write_text("body{}")
    (project / "site" / "img").mkdir()
    (project / "site" / "img" / "a.png").write_bytes(b"\x89PNG")
    page = await _open(t, project / "site" / "index.html")
    doc = await _load(t, page, navigation=True)
    assert doc["status"] == 200 and doc["body"] == b"<h1>hi</h1>" and doc["content_type"] == "text/html"
    css = await _load(t, _base(page) + "/style.css", page)
    assert css["status"] == 200 and css["content_type"] == "text/css"
    img = await _load(t, _base(page) + "/img/a.png", page)
    assert img["status"] == 200 and img["body"] == b"\x89PNG"


async def test_a_page_cannot_fetch_dotfiles_or_another_opens_files(tmp_path):
    # I2: a downloaded report opened from downloads/ runs fetch('/.env') and fetch('/<other>/…').
    t, project = _tool(tmp_path)
    (project / ".env").write_text("SECRET=1")
    (project / "downloads").mkdir()
    (project / "downloads" / "report.html").write_text("<script>fetch('/.env')</script>")
    (project / "downloads" / ".git").mkdir()
    (project / "downloads" / ".git" / "config").write_text("token")
    (project / "downloads" / ".hidden.txt").write_text("x")
    other = await _open(t, project / "site" / "index.html")
    report = await _open(t, project / "downloads" / "report.html")
    root_env = await _load(t, FILES_ORIGIN + "/.env", report)
    assert root_env["status"] == 403                        # not this page's own address
    for url, why in ((_base(report) + "/../.env", b"outside the folder"),
                     (_base(report) + "/%2e%2e/.env", b"outside the folder"),
                     (_base(report) + "/.hidden.txt", b"hidden files are not served"),
                     (_base(report) + "/.git/config", b"hidden files are not served")):
        got = await _load(t, url, report)
        assert got["status"] == 404 and why in got["body"], (url, got)
    # Another open's address is refused to this page even though it is a real one.
    stolen = await _load(t, _base(other) + "/index.html", report)
    assert stolen["status"] == 403
    # A web site that embeds the origin gets nothing either.
    embedded = await _load(t, _base(report) + "/report.html", "https://evil.example/")
    assert embedded["status"] == 403


async def test_escapes_and_symlinks_are_refused(tmp_path):
    t, project = _tool(tmp_path)
    os.symlink(tmp_path / "secret.txt", project / "site" / "link.txt")
    page = await _open(t, project / "site" / "index.html")
    for escape in ("/../../secret.txt", "/link.txt", "/../assets/logo.png"):
        got = await _load(t, _base(page) + escape, page)
        assert got["status"] == 404 and b"outside the folder" in got["body"], escape
    missing = await _load(t, _base(page) + "/nope.css", page)
    assert missing["status"] == 404 and b"no such file" in missing["body"]


async def test_a_folder_is_never_listed(tmp_path):
    t, project = _tool(tmp_path)
    (project / "site" / "sub").mkdir()
    (project / "site" / "sub" / "a.txt").write_text("a")
    page = await _open(t, project / "site" / "index.html")
    got = await _load(t, _base(page) + "/sub/", page)
    assert got["status"] == 404 and b"a.txt" not in got["body"]


async def test_a_huge_file_is_refused_not_read(tmp_path, monkeypatch):
    # M5: the route reads into the Glyph process; a page asking for a video must not stall it.
    from glyph.tools import browser as browser_module
    monkeypatch.setattr(browser_module, "MAX_SERVED_FILE", 10)
    t, project = _tool(tmp_path)
    (project / "site" / "big.bin").write_bytes(b"x" * 11)
    page = await _open(t, project / "site" / "index.html")
    got = await _load(t, _base(page) + "/big.bin", page)
    assert got["status"] == 413


async def test_fetch_file_reads_a_granted_file_from_disk(tmp_path):
    t, project = _tool(tmp_path)
    (project / "site" / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (project / ".env").write_text("SECRET=1")
    page = await _open(t, project / "site" / "index.html")
    raw, ctype, name, attachment = await t._fetch_file(_base(page) + "/logo.png")
    assert raw == b"\x89PNG\r\n\x1a\nfake" and ctype == "image/png" and attachment is False
    with pytest.raises(ValueError, match="outside the folder"):
        await t._fetch_file(_base(page) + "/../.env")
    with pytest.raises(ValueError, match="not an address Glyph gave out"):
        await t._fetch_file(FILES_ORIGIN + "/.env")


# ---- the context: the files origin is routed only in container mode --------------------------------

class _Ctx:
    def __init__(self):
        self.routes: list = []

    async def new_page(self):
        return FakePage()

    def on(self, *a, **k):
        pass

    async def route(self, pattern, handler):
        self.routes.append(pattern)


class _Browser:
    def __init__(self):
        self.ctx = _Ctx()

    def is_connected(self):
        return True

    async def new_context(self, **kw):
        return self.ctx

    async def close(self):
        pass


@pytest.mark.parametrize("mode", ["container", "local"])
async def test_the_files_origin_is_routed_in_container_mode_only(monkeypatch, mode):
    b = _Browser()

    async def fake_open(pw, *, expose, **kw):
        return b, mode, None
    t = BrowserTool()
    t._pw = object()
    monkeypatch.setattr(t, "_open_browser", fake_open)
    await t._ensure_page()
    assert b.ctx.routes == ([FILES_ORIGIN + "/**"] if mode == "container" else [])


# ---- downloads: save_as, since a remote Download has no path ---------------------------------------

class _Download:
    suggested_filename = "report.pdf"
    url = "http://127.0.0.1:5173/report"

    async def path(self):
        # Playwright's own words on a browser from browser_type.connect() (_artifact.py:31-36).
        raise Exception("Path is not available when using browser_type.connect(). "
                        "Use save_as() to save a local copy.")

    async def save_as(self, path):
        Path(path).write_bytes(b"%PDF-1.4 the served bytes")


class _Waiting:
    @property
    def value(self):
        async def v():
            return _Download()
        return v()


class _Expect:
    async def __aenter__(self):
        return _Waiting()

    async def __aexit__(self, *a):
        return False


class _Handle:
    async def evaluate(self, script, *a):
        return {"href": "", "how": "click", "name": ""}

    async def click(self, **kw):
        pass


async def test_click_download_uses_save_as_not_path(tmp_path, monkeypatch):
    import tempfile
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    t, project = _tool(tmp_path)
    t._page.url = "http://127.0.0.1:5173/"
    t._page.expect_download = lambda timeout=None: _Expect()
    t._handles = [_Handle()]
    res = await t._download(BrowserArgs(action="download", element_index=0))
    assert res["ok"] is True, res
    saved = project / res["saved_to"]
    assert saved.read_bytes() == b"%PDF-1.4 the served bytes"
    assert list(scratch.iterdir()) == []          # the temporary copy is gone
