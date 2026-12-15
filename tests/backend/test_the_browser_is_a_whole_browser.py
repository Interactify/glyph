"""The browser is a whole browser, used the way a person uses one.

Asked to find a picture of a game's map for reference, a run guessed image addresses on a CDN and got
404s: it could search, open a page and screenshot it, but it could not see which pictures a page had,
open one at full size or keep it — nor follow a link into a new tab, go back, hover a menu open,
find text, double-click, answer a confirm dialog, choose a file, or use a control inside an iframe.

These run a real browser against a local site built for the test — headless, like every browser a
test starts (conftest), so nothing appears on the screen of the person running the suite.

A review of the first version confirmed 18 defects; the tests below the first group are theirs.
"""
import io
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import pytest_asyncio

from glyph.tools.browser import BrowserArgs, BrowserTool

INDEX = """<!doctype html><html><head><title>Start</title><style>
.menu ul { display: none } .menu:hover ul { display: block } body { font: 16px sans-serif }
</style></head><body>
<h1>Start</h1>
<a id="same" href="page2.html">Page two</a>
<a id="blank" href="page3.html" target="_blank">Open in new tab</a>
<p><img src="img/map.png" alt="World map" width="400" height="225"></p>
<img src="img/pixel.png" alt="" width="1" height="1">
<div style="width:200px;height:120px;background-image:url('img/bg.png')"></div>
<a id="dl" href="files/report.txt">Report</a>
<a id="dlattr" href="files/data.bin" download>Data file</a>
<button id="ask" onclick="document.getElementById('out').textContent = confirm('Delete everything?') ? 'confirmed' : 'cancelled'">Delete</button>
<p id="out">nothing yet</p>
<nav class="menu"><span>Menu</span><ul><li><a href="#hidden">Hidden item</a></li></ul></nav>
<div id="dbl" style="width:120px;height:40px" ondblclick="this.textContent='double ' + (window.n = (window.n || 0) + 1)">Double me</div>
<input type="file" id="f" onchange="document.getElementById('fname').textContent = this.files[0].name"><span id="fname"></span>
<p><iframe src="frame.html" width="320" height="120" name="embed"></iframe></p>
<div style="height:2500px"></div>
<p>split <b>across</b>
   tags</p>
<div style="display:none"><p>secret hidden words</p></div>
<a id="dots" href="files/report.txt" download="..">Dots</a>
<button id="writer" onclick="const w = window.open(''); w.document.write('<h1>written into a new tab</h1>'); w.document.close()">Write a tab</button>
<p>the needle phrase lives down here</p>
</body></html>"""
PAGE2 = "<!doctype html><title>Two</title><h1>Page two</h1><a href='index.html'>Home</a>"
PAGE3 = ("<!doctype html><title>Three</title><h1>Page three, in its own tab</h1>"
         "<button onclick='window.close()'>Close me</button>")
PAGE4 = ("<!doctype html><title>Four</title><h1>Page four</h1>"
         "<script>setTimeout(() => window.open('page2.html'), 50)</script>")
SVG = ('<svg xmlns="http://www.w3.org/2000/svg" width="300" height="150">'
       '<rect width="300" height="150" fill="#c33"/></svg>')
FRAME = ("<!doctype html><title>Frame</title><button onclick=\"this.textContent='pressed inside'\">"
         "Inside frame</button>")
DIALOGS = """<!doctype html><title>Dialogs</title>
<button onclick="out.textContent = confirm('Delete everything?') ? 'confirmed' : 'cancelled'">Delete</button>
<button onclick="setTimeout(() => { out.textContent = confirm('Later?') ? 'later confirmed' : 'later cancelled' }, 1000)">Later</button>
<button onclick="out.textContent = 'nothing happened'">Nothing</button>
<button onmouseenter="out.textContent = confirm('Hovered?') ? 'hover confirmed' : 'hover cancelled'">Hover me</button>
<p id="out">nothing yet</p>
<div style="height:3000px"></div>
<button onclick="out.textContent = confirm('Far down?') ? 'far confirmed' : 'far cancelled'">Far down</button>"""
ERR_A = ("<!doctype html><title>A</title><script>console.error('error on A')</script>"
         "<a href='errb.html' target='_blank'>To B</a>")
ERR_B = "<!doctype html><title>B</title><script>console.error('error on B')</script><h1>B</h1>"
LONG_SRC = "img/map.png?sig=" + "Z" * 300
LINKS = """<!doctype html><title>Links</title>
<a id="xo" download>Elsewhere</a>
<a href="data:text/plain;base64,aGVsbG8gZGF0YQ==">Inline data</a>
<a id="bl">Blob file</a>
<a href="data:text/csv;charset=utf-8,Name%2CAge%0AAlice%2C30">Percent data</a>
<a id="named" download>Named elsewhere</a>
<a href="/export/users">Export users</a>
<script>
document.getElementById('xo').href = 'http://localhost:' + location.port + '/files/data.bin';
document.getElementById('named').href = 'http://localhost:' + location.port + '/get?id=42';
document.getElementById('bl').href = URL.createObjectURL(new Blob(['blob contents'], {type: 'text/plain'}));
</script>"""
UPLOADS = """<!doctype html><title>Uploads</title>
<label role="button">Attach a file<input type="file" style="display:none"
  onchange="document.getElementById('got').textContent = 'label got ' + this.files[0].name"></label>
<div role="button" id="zone">Drop files here<input type="file" style="display:none"
  onchange="document.getElementById('got').textContent = 'zone got ' + this.files[0].name"></div>
<p id="got">nothing yet</p>"""
GALLERY = """<!doctype html><title>Gallery</title>
<img id="a" src="img/a.png" width="100" height="100"><img id="b" src="img/b.png" width="100" height="100">
<img id="c" src="img/c.png" width="100" height="100">"""


def _png(w, h, colour):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (w, h), colour).save(buf, "PNG")
    return buf.getvalue()


class _Handler(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/get?id=42"):
            body = _png(10, 10, (9, 9, 9))
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="map-v3.png"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        for route, ctype, disp, body in (
                ("/export/users", "text/html; charset=UTF-8", "attachment; filename=users.csv", b"id,name\n1,Ann\n"),
                ("/about-map", "text/html", 'inline; filename="map.png"', b"<html>about map</html>"),
                ("/gated/map.png", "text/html", "", b"<html>login</html>")):
            if self.path == route:
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                if disp:
                    self.send_header("Content-Disposition", disp)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
        if self.path.startswith("/search"):
            body = f"<!doctype html><title>Results</title><p>results for {self.path}</p>".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    pytest.importorskip("PIL")
    root = tmp_path_factory.mktemp("site")
    (root / "img").mkdir()
    (root / "files").mkdir()
    (root / "index.html").write_text(INDEX)
    (root / "page2.html").write_text(PAGE2)
    (root / "page3.html").write_text(PAGE3)
    (root / "frame.html").write_text(FRAME)
    (root / "page4.html").write_text(PAGE4)
    (root / "svgpage.html").write_text('<!doctype html><title>Svg</title><img src="img/logo.svg" width="300" height="150">')
    (root / "img/logo.svg").write_text(SVG)
    (root / "dialogs.html").write_text(DIALOGS)
    (root / "erra.html").write_text(ERR_A)
    (root / "errb.html").write_text(ERR_B)
    (root / "links.html").write_text(LINKS)
    (root / "gallery.html").write_text(GALLERY)
    (root / "uploads.html").write_text(UPLOADS)
    (root / "secret.html").write_text("<!doctype html><title>Echo</title><p>password: Tr0ub4dor&amp;3 and  more</p>")
    (root / "turkish.html").write_text(
        '<!doctype html><meta charset="utf-8"><title>Türkçe</title><pre>'
        + "KİŞİSEL VERİLERİN İŞLENMESİ İLE İLGİLİ BİLGİLENDİRME METNİ " * 8
        + "Detaylar için destek@ornek.com adresine yazın" + " SON" * 60 + "</pre><p>"
        + "İ" * 150 + " hedef kelime burada ve sonra biraz daha metin</p>", encoding="utf-8")
    (root / "shortpw.html").write_text(
        "<!doctype html><title>Guide</title><p>Read the setup guide and every step of the checklist before "
        "the release</p><p>Upload emoji and emotions here</p><p>your dev password is dev, keep it</p>")
    (root / "longtoken.html").write_text(
        '<!doctype html><title>Tokens</title><pre>{"ok":false,"requestId":"7f3c9a0e-11aa-4b2c-9d8e-0123456789ab",'
        '"error":"invoice_total_mismatch","detail":"expected_1200_got_1150_for_order_88231_in_region_eu_west_'
        + "x" * 120 + '"}</pre><p>See the file at https://github.com/tas/glyph/blob/master/backend/glyph/tools/'
        'browser.py for details on the tool and more words here to pad the line out</p>')
    (root / "spans.html").write_text(
        "<!doctype html><title>Generated</title><p>Your generated password: <span>Tr</span><span>0</span>"
        "<span>ub</span><span>4</span><span>dor</span><span>&amp;</span><span>3</span> — copy it now</p>"
        "<p>Signup complete, welcome! Your password is zebra quartz violin kettle, more text follows here</p>"
        "<p>zebra quartz violin kettle is what you chose, and then after a while comes the marker word</p>"
        '<pre>{"k":"needle' + "a" * 135 + "Tr0ub4dor&amp;3" + "y" * 200 + '"}</pre>'
        '<pre>{"k":"' + "y" * 200 + "Tr0ub4dor&amp;3" + "a" * 135 + 'mirror"}</pre>')
    (root / "longsrc.html").write_text(f'<!doctype html><title>Long</title><img src="{LONG_SRC}" width="400" height="225">')
    for name, colour in (("a", (255, 0, 0)), ("b", (0, 255, 0)), ("c", (0, 0, 255))):
        (root / f"img/{name}.png").write_bytes(_png(100 + ord(name), 100, colour))
    (root / "img/map.png").write_bytes(_png(1600, 900, (40, 90, 160)))
    (root / "img/pixel.png").write_bytes(_png(1, 1, (0, 0, 0)))
    (root / "img/bg.png").write_bytes(_png(200, 120, (200, 60, 60)))
    (root / "files/report.txt").write_text("quarterly report\n")
    (root / "files/data.bin").write_bytes(b"\x00\x01\x02data")
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Handler, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()


@pytest_asyncio.fixture
async def tool(site, tmp_path):
    t = BrowserTool(vision=True)
    t.base_dir = str(tmp_path / "project")
    Path(t.base_dir).mkdir()
    t.search_url = site + "/search?q={q}"
    try:
        res = await t.run(BrowserArgs(action="navigate", url=site + "/index.html"))
        assert res["ok"], res
        yield t
    finally:
        await t.close()


def _el(read, name):
    return next(e for e in read["elements"] if e["name"] == name)


async def _text(t):
    return (await t.run(BrowserArgs(action="read")))["text"]


async def test_words_in_the_address_bar_are_searched_for(tool):
    res = await tool.run(BrowserArgs(action="navigate", url="victoria 3 map screenshot"))
    assert res["ok"] and res["searched_for"] == "victoria 3 map screenshot"
    assert "victoria+3+map+screenshot" in res["url"]


def test_an_address_is_an_address():
    t = BrowserTool()
    assert t._address("example.com/a") == ("https://example.com/a", False)
    assert t._address("localhost:5173") == ("http://localhost:5173", False)
    assert t._address("http://x.test/") == ("http://x.test/", False)
    assert t._address("api:8000/health") == ("http://api:8000/health", False)   # a compose host
    assert t._address("how big is denmark")[1] is True
    assert t._address("a b")[1] is True
    assert t._address("AC/DC")[1] is False          # looks like an address: never sent to a search


async def test_a_path_is_opened_on_this_site_and_never_searched_for(tool, site):
    assert tool._address("/files/report.txt") == (site + "/files/report.txt", False)
    res = await tool.run(BrowserArgs(action="navigate", url="/page2.html"))
    assert res["ok"] and res["url"] == site + "/page2.html" and "searched_for" not in res
    blank = await tool.run(BrowserArgs(action="new_tab"))
    assert blank["ok"]
    local = await tool.run(BrowserArgs(action="navigate", url="/Users/nobody/private/x.html"))
    assert local["ok"] is False and "searched_for" not in local
    assert "search" not in (tool._page.url or "")
    await tool.run(BrowserArgs(action="switch_tab", tab_index=0))
    here = tool._page.url
    word = await tool.run(BrowserArgs(action="navigate", url="site:github.com"))
    assert word["ok"] is False and "searched_for" not in word and tool._page.url == here
    assert "no page" not in word["error"]


async def test_a_token_that_is_not_an_address_is_refused_truthfully():
    from types import SimpleNamespace
    t = BrowserTool()
    went = []

    async def goto(*a, **k):
        went.append(a)
    t._page = SimpleNamespace(url="http://localhost:5173/app", goto=goto)
    for typed in ("settings/profile", "site:github.com", "C:\\Users\\x\\index.html", "C://Users/x/index.html",
                  "user:secret@localhost:5173/app", "tel:+45"):
        res = await t._navigate(BrowserArgs(action="navigate", url=typed))
        assert res["ok"] is False and "no page" not in res["error"], (typed, res)
    assert not went
    assert t._address("my_api:8000/health") == ("http://my_api:8000/health", False)
    t._page = SimpleNamespace(url="about:blank", goto=goto)
    blank = await t._navigate(BrowserArgs(action="navigate", url="/nonexistent/x.html"))
    assert "no page to resolve" in blank["error"]
    script = await t._navigate(BrowserArgs(action="navigate", url="javascript:alert(1)"))
    assert "does not run JavaScript" in script["error"] and not went


async def test_back_and_forward_walk_the_history(tool, site):
    read = await tool.run(BrowserArgs(action="read"))
    await tool.run(BrowserArgs(action="click", element_index=_el(read, "Page two")["index"]))
    assert "Page two" in await _text(tool)
    back = await tool.run(BrowserArgs(action="back"))
    assert back["ok"] and back["url"].endswith("/index.html")
    fwd = await tool.run(BrowserArgs(action="forward"))
    assert fwd["ok"] and fwd["url"].endswith("/page2.html")
    assert (await tool.run(BrowserArgs(action="reload")))["ok"]


async def test_a_link_that_opens_a_new_tab_is_followed_into_it_and_tabs_can_be_switched(tool):
    read = await tool.run(BrowserArgs(action="read"))
    res = await tool.run(BrowserArgs(action="click", element_index=_el(read, "Open in new tab")["index"]))
    assert res["ok"] and res["opened_tab"]["url"].endswith("/page3.html")
    assert "in its own tab" in await _text(tool)
    tabs = (await tool.run(BrowserArgs(action="tabs")))["tabs"]
    assert len(tabs) == 2 and tabs[1]["active"]
    back = await tool.run(BrowserArgs(action="switch_tab", tab_index=0))
    assert back["ok"] and back["url"].endswith("/index.html")
    closed = await tool.run(BrowserArgs(action="close_tab", tab_index=1))
    assert closed["ok"] and len(closed["tabs"]) == 1


async def test_a_new_tab_opens_where_it_is_told(tool, site):
    res = await tool.run(BrowserArgs(action="new_tab", url=site + "/page2.html"))
    assert res["ok"] and res["url"].endswith("/page2.html"), res
    assert len((await tool.run(BrowserArgs(action="tabs")))["tabs"]) == 2


async def test_hovering_opens_a_menu_whose_item_can_then_be_used(tool):
    read = await tool.run(BrowserArgs(action="read"))
    assert not any(e["name"] == "Hidden item" for e in read["elements"])
    box = await tool._page.locator("nav.menu span").bounding_box()
    res = await tool.run(BrowserArgs(action="hover", x=box["x"] + 5, y=box["y"] + 5))
    assert res["ok"]
    after = await tool.run(BrowserArgs(action="read"))
    assert any(e["name"] == "Hidden item" for e in after["elements"])


async def test_a_double_click_is_a_double_click(tool):
    read = await tool.run(BrowserArgs(action="read"))
    box = await tool._page.locator("#dbl").bounding_box()
    res = await tool.run(BrowserArgs(action="click", x=box["x"] + 10, y=box["y"] + 10, click_count=2))
    assert res["ok"] and "double 1" in await _text(tool)
    assert read["ok"]


async def test_find_goes_to_the_text_like_ctrl_f(tool):
    res = await tool.run(BrowserArgs(action="find", text="needle phrase"))
    assert res["ok"] and res["count"] == 1 and "lives down here" in res["context"]
    assert await tool._page.evaluate("scrollY") > 1000
    none = await tool.run(BrowserArgs(action="find", text="not on this page at all"))
    assert none["ok"] is False and none["count"] == 0     # a miss is a miss, so a repeat of it stops


async def test_the_pictures_on_a_page_can_be_listed_seen_and_kept(tool, tmp_path):
    listed = await tool.run(BrowserArgs(action="images"))
    assert listed["ok"] and listed["skipped_small"] >= 1               # the 1x1 pixel is not content
    world = next(i for i in listed["images"] if i["alt"] == "World map")
    assert world["natural"] == [1600, 900] and world["src"].endswith("/img/map.png")
    assert any(i["kind"] == "background" for i in listed["images"])
    seen = await tool.run(BrowserArgs(action="view_image", image_index=world["index"]))
    assert seen["ok"] and (seen["width"], seen["height"]) == (1600, 900) and seen["screenshot_b64"]
    kept = await tool.run(BrowserArgs(action="download", image_index=world["index"], path="docs/reference/"))
    assert kept["ok"] and kept["saved_to"] == "docs/reference/map.png"
    assert (Path(tool.base_dir) / "docs/reference/map.png").stat().st_size == kept["bytes"]
    again = await tool.run(BrowserArgs(action="download", image_index=world["index"], path="docs/reference/"))
    assert again["saved_to"] == "docs/reference/map.png" and again["already_saved"]   # one copy


async def test_a_file_behind_a_link_or_a_download_button_is_saved_into_the_project(tool):
    read = await tool.run(BrowserArgs(action="read"))
    report = await tool.run(BrowserArgs(action="download", element_index=_el(read, "Report")["index"]))
    assert report["ok"] and report["saved_to"] == "downloads/report.txt"
    read = await tool.run(BrowserArgs(action="read"))
    data = await tool.run(BrowserArgs(action="download", element_index=_el(read, "Data file")["index"]))
    assert data["ok"] and data["saved_to"].startswith("downloads/data") and data["bytes"] == 7


async def test_a_download_cannot_leave_the_project(tool, site):
    res = await tool.run(BrowserArgs(action="download", url=site + "/files/report.txt", path="../outside.txt"))
    assert res["ok"] is False and "outside the project" in res["error"]
    glyph = await tool.run(BrowserArgs(action="download", url=site + "/files/report.txt", path=".glyph/x.txt"))
    assert glyph["ok"] is False


async def test_a_file_can_be_chosen_for_an_upload_from_the_project_only(tool):
    (Path(tool.base_dir) / "notes.txt").write_text("hello")
    read = await tool.run(BrowserArgs(action="read"))
    field = next(e for e in read["elements"] if e.get("type") == "file")
    assert field["role"] == "input", "the read says which input takes a file"
    res = await tool.run(BrowserArgs(action="upload", element_index=field["index"], path="notes.txt"))
    assert res["ok"] and "notes.txt" in await _text(tool)
    outside = await tool.run(BrowserArgs(action="upload", element_index=field["index"], path="/etc/hosts"))
    assert outside["ok"] is False


async def test_a_label_or_a_drop_zone_hands_the_file_to_the_input_it_holds(tool, site):
    (Path(tool.base_dir) / "notes.txt").write_text("hello")
    read = await tool.run(BrowserArgs(action="navigate", url=site + "/uploads.html"))
    for name, got in (("Attach a file", "label got notes.txt"), ("Drop files here", "zone got notes.txt")):
        res = await tool.run(BrowserArgs(action="upload", element_index=_el(read, name)["index"],
                                         path="notes.txt"))
        assert res["ok"], res
        assert got in await _text(tool)


async def test_a_download_link_is_no_upload_and_the_error_names_the_file_input(tool):
    (Path(tool.base_dir) / "notes.txt").write_text("hello")
    read = await tool.run(BrowserArgs(action="read"))
    link = _el(read, "Data file")      # <a download>: a click saves a file and opens no chooser
    field = next(e for e in read["elements"] if e.get("type") == "file")
    res = await tool.run(BrowserArgs(action="upload", element_index=link["index"], path="notes.txt"))
    assert res["ok"] is False
    assert f"file input is element {field['index']}" in res["error"], res["error"]


async def test_a_confirm_is_cancelled_unless_told_otherwise_and_always_reported(tool):
    read = await tool.run(BrowserArgs(action="read"))
    res = await tool.run(BrowserArgs(action="click", element_index=_el(read, "Delete")["index"]))
    assert res["dialogs"] == [{"type": "confirm", "message": "Delete everything?", "answered": "Cancel"}]
    assert "cancelled" in await _text(tool)
    read = await tool.run(BrowserArgs(action="read"))
    assert (await tool.run(BrowserArgs(action="dialog", accept=True)))["armed"] == "OK"
    res = await tool.run(BrowserArgs(action="click", element_index=_el(read, "Delete")["index"]))
    assert res["dialogs"][0]["answered"] == "OK" and "confirmed" in await _text(tool)


async def test_a_control_inside_an_iframe_can_be_clicked(tool):
    read = await tool.run(BrowserArgs(action="read"))
    inside = _el(read, "Inside frame")
    assert inside["frame"] == "embed"
    assert (await tool.run(BrowserArgs(action="click", element_index=inside["index"])))["ok"]
    frame = next(f for f in tool._page.frames if f.name == "embed")
    assert "pressed inside" in await frame.inner_text("body")


async def test_links_say_where_they_go(tool, site):
    read = await tool.run(BrowserArgs(action="read"))
    assert _el(read, "Page two")["href"] == site + "/page2.html"


async def test_a_close_up_of_a_region_and_a_whole_page_screenshot(tool):
    close = await tool.run(BrowserArgs(action="screenshot", x=0, y=0, width=200, height=100))
    assert close["ok"] and close["scope"] == "region" and close["screenshot_b64"]
    whole = await tool.run(BrowserArgs(action="screenshot", full_page=True))
    assert whole["ok"] and whole["scope"] == "full_page"
    from glyph.tools.browser import _image_size
    import base64
    w, h = _image_size(base64.b64decode(whole["screenshot_b64"]))
    assert h > w                                                       # the page is taller than the window


async def test_a_local_file_cannot_be_fetched_from_a_web_page(tool):
    res = await tool.run(BrowserArgs(action="view_image", url="file:///etc/hosts"))
    assert res["ok"] is False


# ── what the review of the first version found ──────────────────────────────────────────────────

async def test_find_reads_a_phrase_across_tags_and_line_breaks_but_not_hidden_text(tool):
    res = await tool.run(BrowserArgs(action="find", text="split across tags"))
    assert res["ok"] and res["count"] == 1
    hidden = await tool.run(BrowserArgs(action="find", text="secret hidden words"))
    assert hidden["ok"] is False


async def test_a_local_file_outside_the_project_is_not_a_page(tool, tmp_path):
    outside = tmp_path / "secret.html"
    outside.write_text("<p>private</p>")
    res = await tool.run(BrowserArgs(action="navigate", url=outside.as_uri()))
    assert res["ok"] is False and "inside the project" in res["error"]
    inside = Path(tool.base_dir) / "page.html"
    inside.write_text("<p>mine</p>")
    assert (await tool.run(BrowserArgs(action="navigate", url=inside.as_uri())))["ok"]


async def test_a_download_named_dot_dot_stays_inside_the_project(tool, tmp_path):
    read = await tool.run(BrowserArgs(action="read"))
    for _ in range(2):
        res = await tool.run(BrowserArgs(action="download", element_index=_el(read, "Dots")["index"]))
        assert res["ok"], res
        saved = (Path(tool.base_dir) / res["saved_to"]).resolve()
        assert Path(tool.base_dir).resolve() in saved.parents
        read = await tool.run(BrowserArgs(action="read"))
    assert not any(p.name.startswith("project-") for p in tmp_path.iterdir())


async def test_the_same_download_twice_is_one_file(tool, site):
    first = await tool.run(BrowserArgs(action="download", url=site + "/files/report.txt"))
    again = await tool.run(BrowserArgs(action="download", url=site + "/files/report.txt"))
    assert again["saved_to"] == first["saved_to"] and again["already_saved"] is True


async def _dialog_page(tool, site):
    await tool.run(BrowserArgs(action="navigate", url=site + "/dialogs.html"))
    return await tool.run(BrowserArgs(action="read"))


async def test_a_read_between_arming_and_the_click_does_not_use_the_answer_up(tool, site):
    read = await _dialog_page(tool, site)
    assert (await tool.run(BrowserArgs(action="dialog", accept=True)))["ok"]
    read = await tool.run(BrowserArgs(action="read"))              # "always read before you click"
    res = await tool.run(BrowserArgs(action="click", element_index=_el(read, "Delete")["index"]))
    assert res["dialogs"][0]["answered"] == "OK" and "confirmed" in await _text(tool)
    assert (await tool.run(BrowserArgs(action="dialog")))["ok"] is False   # accept must be said


async def test_an_answer_the_click_did_not_use_is_gone_and_says_so(tool, site):
    read = await _dialog_page(tool, site)
    await tool.run(BrowserArgs(action="dialog", accept=True))
    res = await tool.run(BrowserArgs(action="click", element_index=_el(read, "Nothing")["index"]))
    assert "dialog_answer_unused" in res
    read = await tool.run(BrowserArgs(action="read"))
    later = await tool.run(BrowserArgs(action="click", element_index=_el(read, "Delete")["index"]))
    assert later["dialogs"][0]["answered"] == "Cancel"


async def test_a_confirm_a_click_shows_a_moment_later_is_answered_as_armed(tool, site):
    read = await _dialog_page(tool, site)
    await tool.run(BrowserArgs(action="dialog", accept=True))
    res = await tool.run(BrowserArgs(action="click", element_index=_el(read, "Later")["index"]))
    assert res["dialogs"][0] == {"type": "confirm", "message": "Later?", "answered": "OK"}
    assert "dialog_answer_unused" not in res and "later confirmed" in await _text(tool)


async def test_an_armed_answer_expires_after_a_few_other_actions(tool, site):
    read = await _dialog_page(tool, site)
    await tool.run(BrowserArgs(action="dialog", accept=True))
    reads = [await tool.run(BrowserArgs(action="read")) for _ in range(4)]
    assert "dialog_answer_unused" not in reads[2] and "dialog_answer_unused" in reads[3]
    res = await tool.run(BrowserArgs(action="click", element_index=_el(reads[3], "Delete")["index"]))
    assert res["dialogs"][0]["answered"] == "Cancel"


async def test_an_armed_answer_does_not_outlive_an_action_that_failed(tool, site, monkeypatch):
    import asyncio
    await _dialog_page(tool, site)
    await tool.run(BrowserArgs(action="dialog", accept=True))
    with pytest.raises(asyncio.TimeoutError):                         # a call the loop gave up on
        await asyncio.wait_for(tool.run(BrowserArgs(action="wait", ms=5000)), 0.2)
    await tool._page.evaluate("setTimeout(() => confirm('From a timer?'), 0)")
    await asyncio.sleep(0.5)
    looked = await tool.run(BrowserArgs(action="read"))
    assert looked["dialogs"][0]["answered"] == "Cancel"
    res = await tool.run(BrowserArgs(action="click", element_index=_el(looked, "Delete")["index"]))
    assert res["dialogs"][0]["answered"] == "Cancel"

    await tool.run(BrowserArgs(action="dialog", accept=True))

    async def _raises(args):
        raise Exception("Page.goto: net::ERR_ABORTED")
    monkeypatch.setattr(tool, "_navigate", _raises)
    with pytest.raises(Exception):
        await tool.run(BrowserArgs(action="navigate", url=site + "/page2.html"))
    assert tool._dialog_answer is None


async def test_an_answer_armed_on_one_tab_is_dropped_when_you_switch_tabs(tool, site):
    import time
    await _dialog_page(tool, site)
    await tool.run(BrowserArgs(action="new_tab", url=site + "/dialogs.html"))
    await tool.run(BrowserArgs(action="switch_tab", tab_index=0))
    await tool.run(BrowserArgs(action="dialog", accept=True))
    moved = await tool.run(BrowserArgs(action="switch_tab", tab_index=1))
    assert "tab" in moved["dialog_answer_unused"]
    read = await tool.run(BrowserArgs(action="read"))
    began = time.monotonic()
    res = await tool.run(BrowserArgs(action="click", element_index=_el(read, "Delete")["index"]))
    assert res["dialogs"][0]["answered"] == "Cancel" and "dialog_answer_unused" not in res
    assert time.monotonic() - began < 3


async def test_a_hover_or_scroll_between_arming_and_the_click_does_not_use_the_answer_up(tool, site):
    import time
    read = await _dialog_page(tool, site)
    await tool.run(BrowserArgs(action="dialog", accept=True))
    far = _el(read, "Far down")["index"]
    for step in (BrowserArgs(action="scroll", element_index=far), BrowserArgs(action="hover", element_index=far)):
        began = time.monotonic()
        res = await tool.run(step)
        assert res["ok"] and "dialog_answer_unused" not in res and time.monotonic() - began < 2.5, res
    read = await tool.run(BrowserArgs(action="read"))
    res = await tool.run(BrowserArgs(action="click", element_index=_el(read, "Far down")["index"]))
    assert res["dialogs"][0]["answered"] == "OK" and "far confirmed" in await _text(tool)


async def test_a_click_that_never_reached_the_page_keeps_the_answer(tool, site):
    import time
    read = await _dialog_page(tool, site)
    await tool.run(BrowserArgs(action="dialog", accept=True))
    began = time.monotonic()
    missed = await tool.run(BrowserArgs(action="click", element_index=999))
    assert missed["ok"] is False and "dialog_answer_kept" in missed and "dialog_answer_unused" not in missed
    assert time.monotonic() - began < 2.5
    read = await tool.run(BrowserArgs(action="read"))
    res = await tool.run(BrowserArgs(action="click", element_index=_el(read, "Delete")["index"]))
    assert res["dialogs"][0]["answered"] == "OK"


async def test_a_failed_click_that_expires_the_answer_does_not_also_say_it_is_kept(tool, site):
    await _dialog_page(tool, site)
    await tool.run(BrowserArgs(action="dialog", accept=True))
    reads = [await tool.run(BrowserArgs(action="read")) for _ in range(3)]
    assert all("dialog_answer_unused" not in r for r in reads)
    missed = await tool.run(BrowserArgs(action="click", element_index=999))
    assert missed["ok"] is False
    assert "dialog_answer_unused" in missed and "dialog_answer_kept" not in missed, missed
    read = await tool.run(BrowserArgs(action="read"))
    res = await tool.run(BrowserArgs(action="click", element_index=_el(read, "Delete")["index"]))
    assert res["dialogs"][0]["answered"] == "Cancel"


async def test_a_dialog_a_hover_shows_is_answered_as_armed(tool, site):
    read = await _dialog_page(tool, site)
    await tool.run(BrowserArgs(action="dialog", accept=True))
    res = await tool.run(BrowserArgs(action="hover", element_index=_el(read, "Hover me")["index"]))
    assert res["dialogs"][0] == {"type": "confirm", "message": "Hovered?", "answered": "OK"}


async def test_a_dialog_nobody_armed_for_gets_the_default_and_leaves_the_answer_armed(tool, site):
    import asyncio
    read = await _dialog_page(tool, site)
    await tool.run(BrowserArgs(action="dialog", accept=True))
    await tool._page.evaluate("setTimeout(() => confirm('From a timer?'), 0)")
    await asyncio.sleep(0.5)                                         # it shows while no action runs
    looked = await tool.run(BrowserArgs(action="read"))
    assert looked["dialogs"][0] == {"type": "confirm", "message": "From a timer?", "answered": "Cancel"}
    res = await tool.run(BrowserArgs(action="click", element_index=_el(looked, "Delete")["index"]))
    assert res["dialogs"][0]["answered"] == "OK"


async def test_an_image_index_belongs_to_the_page_it_was_listed_on(tool, site):
    await tool.run(BrowserArgs(action="images"))
    await tool.run(BrowserArgs(action="navigate", url=site + "/page2.html"))
    res = await tool.run(BrowserArgs(action="view_image", image_index=0))
    assert res["ok"] is False and "page changed" in res["error"]


async def test_the_result_of_a_click_that_opened_a_tab_describes_that_tab(tool):
    read = await tool.run(BrowserArgs(action="read"))
    res = await tool.run(BrowserArgs(action="click", element_index=_el(read, "Open in new tab")["index"]))
    assert res["new_url"].endswith("/page3.html") and res["opened_tab"]["index"] == 1


async def test_a_tab_a_page_opens_on_its_own_does_not_take_over(tool, site):
    opened = await tool.run(BrowserArgs(action="navigate", url=site + "/page4.html"))
    waited = await tool.run(BrowserArgs(action="wait", ms=600))
    read = await tool.run(BrowserArgs(action="read"))
    assert read["url"].endswith("/page4.html")
    assert any("tabs_opened" in r for r in (opened, waited, read))
    assert len((await tool.run(BrowserArgs(action="tabs")))["tabs"]) == 2


async def test_a_tab_written_into_with_document_write_can_be_read(tool):
    read = await tool.run(BrowserArgs(action="read"))
    res = await tool.run(BrowserArgs(action="click", element_index=_el(read, "Write a tab")["index"]))
    assert "opened_tab" in res
    assert "written into a new tab" in await _text(tool)


async def test_a_click_that_closes_its_own_tab_hands_back_to_the_previous_one(tool):
    read = await tool.run(BrowserArgs(action="read"))
    await tool.run(BrowserArgs(action="click", element_index=_el(read, "Open in new tab")["index"]))
    read = await tool.run(BrowserArgs(action="read"))
    res = await tool.run(BrowserArgs(action="click", element_index=_el(read, "Close me")["index"]))
    assert res["ok"]
    tabs = (await tool.run(BrowserArgs(action="tabs")))["tabs"]
    assert len(tabs) == 1 and tabs[0]["url"].endswith("/index.html")
    only = await tool.run(BrowserArgs(action="close_tab"))
    assert only["ok"] is False and "only tab" in only["error"]


async def test_tabs_stop_at_a_limit(tool, site):
    tool.MAX_TABS = 2
    assert (await tool.run(BrowserArgs(action="new_tab", url=site + "/page2.html")))["ok"]
    refused = await tool.run(BrowserArgs(action="new_tab", url=site + "/page2.html"))
    assert refused["ok"] is False and "tabs are open already" in refused["error"]


async def test_an_svg_picture_is_shown_as_pixels(tool, site):
    await tool.run(BrowserArgs(action="navigate", url=site + "/svgpage.html"))
    listed = await tool.run(BrowserArgs(action="images"))
    res = await tool.run(BrowserArgs(action="view_image", image_index=listed["images"][0]["index"]))
    assert res["ok"] and res["screenshot_b64"] and res["width"] >= 100
    assert len((await tool.run(BrowserArgs(action="tabs")))["tabs"]) == 1     # drawn in no visible tab


def test_only_png_or_jpeg_reaches_the_model():
    from PIL import Image
    from glyph.tools.browser import _fit_for_model
    for fmt in ("WEBP", "GIF"):
        buf = io.BytesIO()
        Image.new("RGB", (64, 64), (1, 2, 3)).save(buf, fmt)
        out = _fit_for_model(buf.getvalue())
        assert out[:8] == b"\x89PNG\r\n\x1a\n", fmt


def test_find_is_not_page_input_and_tab_switches_are_capped():
    from glyph.agent.loop import _BROWSER_INPUT_ACTIONS
    assert "find" not in _BROWSER_INPUT_ACTIONS and "switch_tab" in _BROWSER_INPUT_ACTIONS


# ── what the recheck of the whole-browser change found ──────────────────────────────────────────

async def test_console_speaks_for_the_tab_it_is_asked_in(tool, site):
    await tool.run(BrowserArgs(action="navigate", url=site + "/erra.html"))
    read = await tool.run(BrowserArgs(action="read"))
    opened = await tool.run(BrowserArgs(action="click", element_index=_el(read, "To B")["index"]))
    assert opened["opened_tab"]["url"].endswith("/errb.html")
    in_b = await tool.run(BrowserArgs(action="console"))
    assert in_b["url"].endswith("/errb.html") and [e["text"] for e in in_b["errors"]] == ["error on B"]
    await tool.run(BrowserArgs(action="switch_tab", tab_index=0))
    in_a = await tool.run(BrowserArgs(action="console"))
    assert in_a["url"].endswith("/erra.html") and [e["text"] for e in in_a["errors"]] == ["error on A"]
    await tool.run(BrowserArgs(action="new_tab", url=site + "/page2.html"))
    clean = await tool.run(BrowserArgs(action="console"))
    assert clean["count"] == 0 and clean["errors"] == []


async def test_find_never_shows_a_password_the_page_echoes_whatever_its_case(tool, site):
    from glyph.knowledge.surfaces import Account
    tool.accounts = [Account(name="a", username="u@x.test", password="Tr0ub4dor&3")]
    await tool.run(BrowserArgs(action="navigate", url=site + "/secret.html"))
    res = await tool.run(BrowserArgs(action="find", text="password"))
    assert res["ok"] and res["count"] == 1
    assert "tr0ub4dor" not in str(res).lower()
    assert "password:" in res["context"]                                # the case of the rest is kept


def _without_pixels(res):
    return str({k: v for k, v in res.items() if k != "screenshot_b64"})


async def test_find_shows_the_match_inside_one_long_token(tool, site):
    await tool.run(BrowserArgs(action="navigate", url=site + "/longtoken.html"))
    for needle in ("invoice_total_mismatch", "browser.py"):
        res = await tool.run(BrowserArgs(action="find", text=needle))
        assert res["count"] == 1 and needle in res["context"], res["context"]
        assert all(needle in m for m in res["matches"])


async def test_find_shows_the_match_after_many_dotted_capital_i(tool, site):
    await tool.run(BrowserArgs(action="navigate", url=site + "/turkish.html"))
    for needle in ("destek@ornek.com", "hedef kelime"):
        res = await tool.run(BrowserArgs(action="find", text=needle))
        assert res["count"] == 1 and needle in res["context"], res["context"]
        assert all(needle in m for m in res["matches"])
    typed = await tool.run(BrowserArgs(action="find", text="kişisel verilerin"))
    assert typed["count"] == 8


async def test_a_short_password_hides_itself_and_not_the_words_around_a_match(tool, site):
    from glyph.knowledge.surfaces import Account
    tool.accounts = [Account(name="a", username="u", password="dev"), Account(name="b", username="v", password="demo")]
    await tool.run(BrowserArgs(action="navigate", url=site + "/shortpw.html"))
    for needle in ("every step", "emoji"):
        res = await tool.run(BrowserArgs(action="find", text=needle))
        assert needle in res["context"], res["context"]
    shown = await tool.run(BrowserArgs(action="find", text="keep it"))
    assert "is [redacted], keep it" in shown["context"], shown["context"]


async def test_find_never_shows_a_password_split_across_spans_or_cut_by_the_window(tool, site):
    import re
    from glyph.knowledge.surfaces import Account
    tool.accounts = [Account(name="a", username="u", password="Tr0ub4dor&3"),
                     Account(name="b", username="v", password="zebra quartz violin kettle")]
    await tool.run(BrowserArgs(action="navigate", url=site + "/spans.html"))
    split = await tool.run(BrowserArgs(action="find", text="generated password"))
    assert split["count"] == 1 and "tr0ub4dor" not in re.sub(r"\s", "", _without_pixels(split)).lower()
    for marker in ("Signup", "marker word"):
        res = await tool.run(BrowserArgs(action="find", text=marker))
        assert res["count"] == 1
        assert not any(w in _without_pixels(res).lower() for w in ("zebra", "quartz", "violin", "kettle")), res
    for marker in ("needle", "mirror"):
        res = await tool.run(BrowserArgs(action="find", text=marker))
        assert marker in res["context"]
        assert not any(p in _without_pixels(res).lower() for p in ("tr0", "ub4", "dor", "r&3")), res["context"]


async def test_a_tab_the_page_could_not_open_is_explained_once(tool, site):
    tool.MAX_TABS = 1
    read = await tool.run(BrowserArgs(action="read"))
    res = await tool.run(BrowserArgs(action="click", element_index=_el(read, "Open in new tab")["index"]))
    assert res["ok"] and res["tabs_refused"]["count"] == 1 and "close_tab" in res["tabs_refused"]["note"]
    refused = await tool.run(BrowserArgs(action="new_tab", url=site + "/page2.html"))
    assert refused["ok"] is False and "tab_index" in refused["error"] and "tabs_refused" not in refused
    after = await tool.run(BrowserArgs(action="read"))
    assert "tabs_refused" not in after


async def test_a_link_download_does_what_the_click_would_have_done(tool, site):
    await tool.run(BrowserArgs(action="navigate", url=site + "/links.html"))
    read = await tool.run(BrowserArgs(action="read"))
    elsewhere = await tool.run(BrowserArgs(action="download", element_index=_el(read, "Elsewhere")["index"]))
    assert elsewhere["ok"] and elsewhere["bytes"] == 7, elsewhere             # another origin: fetched
    assert tool._page.url.endswith("/links.html")                             # and the page stayed
    inline = await tool.run(BrowserArgs(action="download", element_index=_el(read, "Inline data")["index"]))
    assert inline["ok"] and (Path(tool.base_dir) / inline["saved_to"]).read_bytes() == b"hello data"
    blob = await tool.run(BrowserArgs(action="download", element_index=_el(read, "Blob file")["index"]))
    assert blob["ok"] and (Path(tool.base_dir) / blob["saved_to"]).read_bytes() == b"blob contents"


async def test_a_download_path_without_an_extension_keeps_the_file_and_says_where(tool, site):
    res = await tool.run(BrowserArgs(action="download", url=site + "/img/map.png", path="assets/reference"))
    assert res["ok"] and res["saved_to"] == "downloads/map.png" and res["path_not_used"] == "assets/reference"
    assert "assets/reference/" in res["note"] and not (Path(tool.base_dir) / "assets/reference").exists()
    ok = await tool.run(BrowserArgs(action="download", url=site + "/img/map.png", path="assets/reference/"))
    assert ok["saved_to"] == "assets/reference/map.png"


async def test_a_clicked_download_is_kept_even_when_its_path_was_ambiguous(tool):
    read = await tool.run(BrowserArgs(action="read"))
    res = await tool.run(BrowserArgs(action="download", element_index=_el(read, "Data file")["index"],
                                     path="secrets/data"))
    assert res["ok"] and res["saved_to"] == "downloads/data.bin" and res["bytes"] == 7
    assert res["path_not_used"] == "secrets/data" and not (Path(tool.base_dir) / "secrets/data").exists()


async def test_a_fetched_download_keeps_the_name_the_server_gives_it(tool, site):
    direct = await tool.run(BrowserArgs(action="download", url=site + "/get?id=42"))
    assert direct["ok"] and direct["saved_to"] == "downloads/map-v3.png", direct
    await tool.run(BrowserArgs(action="navigate", url=site + "/links.html"))
    read = await tool.run(BrowserArgs(action="read"))
    linked = await tool.run(BrowserArgs(action="download", element_index=_el(read, "Named elsewhere")["index"]))
    assert linked["ok"] and linked["saved_to"] == "downloads/map-v3.png" and linked["already_saved"]


async def test_an_attachment_served_as_html_is_still_the_file(tool, site):
    await tool.run(BrowserArgs(action="navigate", url=site + "/links.html"))
    read = await tool.run(BrowserArgs(action="read"))
    res = await tool.run(BrowserArgs(action="download", element_index=_el(read, "Export users")["index"]))
    assert res["ok"] and res["saved_to"] == "downloads/users.csv", res
    assert (Path(tool.base_dir) / res["saved_to"]).read_bytes() == b"id,name\n1,Ann\n"
    for about in ("/about-map", "/gated/map.png"):
        page = await tool.run(BrowserArgs(action="download", url=site + about))
        assert page["ok"] is False and "web page" in page["error"], page


async def test_a_percent_encoded_data_link_is_saved_decoded(tool, site):
    await tool.run(BrowserArgs(action="navigate", url=site + "/links.html"))
    read = await tool.run(BrowserArgs(action="read"))
    res = await tool.run(BrowserArgs(action="download", element_index=_el(read, "Percent data")["index"]))
    assert res["ok"] and (Path(tool.base_dir) / res["saved_to"]).read_bytes() == b"Name,Age\nAlice,30"


def test_a_data_address_is_decoded_as_a_browser_decodes_it():
    from glyph.tools.browser import _decode_data_url, _disposition_name
    assert _decode_data_url("data:text/plain;base64,aGVsbG8g%0AZGF0YQ%3D%3D") == (b"hello data", "text/plain")
    assert _decode_data_url("data:,100%")[0] == b"100%"
    with pytest.raises(ValueError):
        _decode_data_url("data:text/plain;base64,not*base64")
    assert _disposition_name("attachment; filename*=UTF-8''caf%C3%A9.png; filename=\"x.png\"") == "café.png"
    assert _disposition_name('attachment; filename="../../evil.png"') == "evil.png"
    assert _disposition_name("inline") == ""


async def test_a_screenshot_says_which_window_it_shows(tool):
    shot = await tool.run(BrowserArgs(action="screenshot", width=375, height=812))
    assert shot["ok"] and shot["scope"] == "page" and shot["viewport"]["width"] != 375
    assert "resize" in shot["note"]
    await tool.run(BrowserArgs(action="resize", width=375, height=812))
    again = await tool.run(BrowserArgs(action="screenshot", width=375, height=812))
    assert again["viewport"] == {"width": 375, "height": 812} and "note" not in again
    await tool.run(BrowserArgs(action="resize", width=1280, height=720))
    crop = await tool.run(BrowserArgs(action="screenshot", x=0, y=0, width=375, height=812))
    assert crop["scope"] == "region" and crop["region"]["height"] == crop["viewport"]["height"] < 812
    assert "clipped" in crop["note"]


async def test_an_image_number_means_the_picture_shown_with_it(tool, site):
    await tool.run(BrowserArgs(action="navigate", url=site + "/gallery.html"))
    listed = await tool.run(BrowserArgs(action="images"))
    assert [i["src"].rsplit("/", 1)[-1] for i in listed["images"]] == ["a.png", "b.png", "c.png"]
    await tool._page.evaluate("document.getElementById('a').remove()")
    later = await tool.run(BrowserArgs(action="images", offset=20))
    assert later["list_changed"] is True
    kept = await tool.run(BrowserArgs(action="download", image_index=1))
    assert kept["saved_to"].endswith("b.png")                                # not c.png, now at 1


async def test_a_relisted_image_number_is_said_to_mean_the_new_picture(tool, site):
    await tool.run(BrowserArgs(action="navigate", url=site + "/gallery.html"))
    await tool.run(BrowserArgs(action="images"))
    await tool._page.evaluate("document.getElementById('a').remove()")
    again = await tool.run(BrowserArgs(action="images"))
    assert again["list_changed"] and again["renumbered"] == [0, 1] and again["still_meant"] == [2]
    assert "THIS list" in again["list_note"]
    kept = await tool.run(BrowserArgs(action="download", image_index=0))
    assert kept["saved_to"].endswith("b.png")                                # what this list showed at 0


async def test_a_shortened_image_address_is_marked_and_still_reaches_the_picture(tool, site):
    await tool.run(BrowserArgs(action="navigate", url=site + "/longsrc.html"))
    listed = await tool.run(BrowserArgs(action="images"))
    entry = listed["images"][0]
    assert entry["src"].endswith("…") and entry["src_truncated"] is True and "image_index" in listed["hint"]
    seen = await tool.run(BrowserArgs(action="view_image", url=entry["src"]))
    assert seen["ok"] and (seen["width"], seen["height"]) == (1600, 900)


# ── the run loop around the browser (a fake browser: no window, no Playwright) ─────────────────

def _looping_run(turns, answer):
    from glyph.agent.llm import AssistantTurn
    from glyph.tools.base import Tool, ToolRegistry
    from pydantic import BaseModel

    class _A(BaseModel):
        action: str = ""
        url: str = ""
        text: str = ""
        path: str = ""
        content: str = ""
        command: str = ""
        element_index: int | None = None
        image_index: int | None = None

    class _B(Tool):
        name, description, args_model = "browser", "fake", _A

        def __init__(self):
            self.calls = []
            self.url = ""

        async def run(self, args):
            self.calls.append(args.model_dump())
            if args.action == "navigate":
                self.url = args.url
            return answer(self, args)

    class _F(Tool):
        name, description, args_model = "files", "fake", _A

        def __init__(self):
            self.files = {}

        async def run(self, args):
            before = self.files.get(args.path)
            after = (before or "") + args.content if args.action == "append" else args.content
            self.files[args.path] = after
            return {"ok": True, "path": args.path, **({"unchanged": True} if before == after else {})}

    class _Sh(Tool):
        name, description, args_model = "shell", "fake", _A

        async def run(self, args):
            return {"ok": True, "exit_code": 0, "stdout": "", "stderr": ""}

    class _LLM:
        def __init__(self, t):
            self.t = t

        async def complete(self, *a, **kw):
            return self.t.pop(0) if self.t else AssistantTurn(content="done", tool_calls=[])

    b = _B()
    return b, ToolRegistry([b, _F(), _Sh()]), _LLM(turns)


def _calls(*specs):
    import json
    from glyph.agent.llm import AssistantTurn, ToolCall
    return [AssistantTurn(content="", tool_calls=[ToolCall(f"c{i}", name, json.dumps(a))])
            for i, (name, a) in enumerate(specs)]


def _ok(tool, args):
    return {"ok": True, "action_done": args.action}


def _find_misses(tool, args):
    if args.action == "find":
        if args.text == "hit":
            return {"ok": True, "action_done": "find", "count": 1}
        return {"ok": False, "action_done": "find", "count": 0, "error": "not on this page"}
    return _ok(tool, args)


async def test_different_words_missing_on_different_pages_do_not_stop_the_run():
    from glyph.agent.loop import run_agent
    words = ["map", "world map", "provinces", "regions", "terrain", "europe", "screenshot", "atlas"]
    specs = []
    for i, w in enumerate(words):
        specs += [("browser", {"action": "navigate", "url": f"http://x.test/p{i}"}),
                  ("browser", {"action": "find", "text": w})]
    specs += [("browser", {"action": "navigate", "url": "http://x.test/right"}),
              ("browser", {"action": "find", "text": "hit"})]
    b, reg, llm = _looping_run(_calls(*specs), _find_misses)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0)
    assert [c["text"] for c in b.calls if c["action"] == "find"][-1] == "hit"
    assert len([c for c in b.calls if c["action"] == "find"]) == len(words) + 1


async def test_the_same_words_are_looked_for_again_after_the_page_changed():
    from glyph.agent.loop import run_agent
    specs = []
    for i in range(4):
        specs += [("browser", {"action": "find", "text": "Add to cart"}),
                  ("browser", {"action": "click", "element_index": i})]
    b, reg, llm = _looping_run(_calls(*specs), _find_misses)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0)
    assert len([c for c in b.calls if c["action"] == "find"]) == 4


async def test_the_same_find_or_download_on_a_newly_opened_page_is_not_a_repeat():
    from glyph.agent.loop import run_agent
    specs = []
    for i in range(3):
        specs += [("browser", {"action": "navigate", "url": f"http://x.test/p{i}"}),
                  ("browser", {"action": "images"}),
                  ("browser", {"action": "download", "image_index": 0}),
                  ("browser", {"action": "find", "text": "price"})]
    b, reg, llm = _looping_run(_calls(*specs), _ok)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0)
    assert len([c for c in b.calls if c["action"] == "download"]) == 3
    assert len([c for c in b.calls if c["action"] == "find"]) == 3


async def test_the_same_navigate_is_still_a_repeat():
    from glyph.agent.loop import run_agent
    specs = [("browser", {"action": "navigate", "url": "http://x.test/same"})] * 5
    b, reg, llm = _looping_run(_calls(*specs), _ok)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0)
    assert len([c for c in b.calls if c["action"] == "navigate"]) < 5


async def test_a_click_that_re_tests_each_fix_is_never_capped():
    from glyph.agent.loop import run_agent
    specs = []
    for i in range(45):
        specs += [("files", {"action": "write", "path": "app.js", "content": f"v{i}"}),
                  ("browser", {"action": "navigate", "url": "http://localhost:5173"}),
                  ("browser", {"action": "click", "element_index": 3}),
                  ("browser", {"action": "back"})]
    b, reg, llm = _looping_run(_calls(*specs), _ok)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0, verify_before_done=False)
    assert len([c for c in b.calls if c["action"] == "click"]) == 45
    assert len([c for c in b.calls if c["action"] == "back"]) == 45


async def test_a_click_sent_without_end_is_refused_in_words_that_fit_a_click():
    from glyph.agent.loop import _SAME_INPUT_MAX, run_agent
    from glyph.agent import events as ev
    specs = [("browser", {"action": "click", "element_index": 3})] * (_SAME_INPUT_MAX + 1)
    b, reg, llm = _looping_run(_calls(*specs), _ok)
    got = []
    await run_agent("x", llm, reg, got.append, max_steps=0, verify_before_done=False)
    assert len(b.calls) == _SAME_INPUT_MAX
    refusal = next(e.result["error"] for e in got
                   if isinstance(e, ev.ToolCallResult) and (e.result or {}).get("repeated"))
    assert "click" in refusal and "hold_ms" not in refusal and "NOT been verified" in refusal


def _halted_for_repeating_find(events):
    # The no-progress halt names the bucket it counted ('browser:find'). A model that then keeps sending
    # finds that are refused is stopped by the unproductive-turns backstop instead — that one is right.
    from glyph.agent import events as ev
    return any(isinstance(e, ev.AssistantMessageComplete) and "browser:find" in (e.content or "") for e in events)


async def test_the_same_find_between_the_same_key_press_is_refused():
    from glyph.agent.loop import run_agent
    specs = []
    for _ in range(30):
        specs += [("browser", {"action": "find", "text": "Paused"}), ("browser", {"action": "press", "key": "Escape"})]
    b, reg, llm = _looping_run(_calls(*specs), _find_misses)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0)
    assert len([c for c in b.calls if c["action"] == "find"]) <= 4


async def test_the_same_find_between_the_same_click_is_refused_even_re_cased():
    from glyph.agent.loop import run_agent
    specs = []
    for i in range(30):
        specs += [("browser", {"action": "find", "text": ["Paused", "paused", " PAUSED "][i % 3]}),
                  ("browser", {"action": "click", "element_index": 3})]
    b, reg, llm = _looping_run(_calls(*specs), _find_misses)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0)
    assert len([c for c in b.calls if c["action"] == "find"]) <= 4


async def test_many_different_words_missing_on_one_unchanged_page_are_bounded_without_a_stuck_halt():
    from glyph.agent.loop import _FIND_MISSES_PER_PAGE, run_agent
    specs = [("browser", {"action": "navigate", "url": "http://x.test/p"})]
    specs += [("browser", {"action": "find", "text": f"word{i}"}) for i in range(60)]
    b, reg, llm = _looping_run(_calls(*specs), _find_misses)
    got = []
    await run_agent("x", llm, reg, got.append, max_steps=0)
    assert len([c for c in b.calls if c["action"] == "find"]) == _FIND_MISSES_PER_PAGE
    assert not _halted_for_repeating_find(got)


async def test_an_absence_checklist_on_one_page_runs_in_full():
    from glyph.agent.loop import run_agent
    specs = [("browser", {"action": "navigate", "url": "http://x.test/p"})]
    specs += [("browser", {"action": "find", "text": f"Fatal error {i}"}) for i in range(10)]
    b, reg, llm = _looping_run(_calls(*specs), _find_misses)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0)
    assert len([c for c in b.calls if c["action"] == "find"]) == 10


async def test_the_same_phrase_on_page_after_page_is_never_refused():
    from glyph.agent.loop import run_agent
    specs = []
    for i in range(12):
        specs += [("browser", {"action": "navigate", "url": f"http://x.test/p{i}"}),
                  ("browser", {"action": "find", "text": "price"})]
    specs += [("browser", {"action": "navigate", "url": "http://x.test/right"}), ("browser", {"action": "find", "text": "hit"})]
    b, reg, llm = _looping_run(_calls(*specs), _find_misses)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0)
    assert len([c for c in b.calls if c["action"] == "find"]) == 13


async def test_the_same_phrase_after_a_click_that_moves_the_address_is_looked_for_again():
    from glyph.agent.loop import run_agent

    def paging(tool, args):
        if args.action == "click":
            tool.n = getattr(tool, "n", 0) + 1
            return {"ok": True, "action_done": "click", "new_url": f"http://x.test/list?page={tool.n}"}
        return _find_misses(tool, args)
    specs = []
    for _ in range(10):
        specs += [("browser", {"action": "find", "text": "Add to cart"}), ("browser", {"action": "click", "element_index": 7})]
    b, reg, llm = _looping_run(_calls(*specs), paging)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0)
    assert len([c for c in b.calls if c["action"] == "find"]) == 10


async def test_a_notes_file_does_not_reopen_the_input_cap():
    from glyph.agent.loop import _SAME_INPUT_MAX, run_agent
    specs = []
    for i in range(300):
        if i % 30 == 0:
            specs.append(("files", {"action": "append", "path": "NOTES.md", "content": f"switch {i}: still wrong\n"}))
        specs.append(("browser", {"action": "switch_tab", "tab_index": i % 2}))
    b, reg, llm = _looping_run(_calls(*specs), _ok)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0, verify_before_done=False)
    assert len(b.calls) == 2 * _SAME_INPUT_MAX


@pytest.mark.parametrize("large", [False, True])
async def test_a_rewrite_that_changes_nothing_does_not_reopen_the_input_cap(large):
    from glyph.agent.loop import _SAME_INPUT_MAX, run_agent
    specs = []
    for i in range(20):
        specs.append(("files", {"action": "write", "path": "a.js" if i % 2 else "b.js", "content": "same"}))
        specs += [("browser", {"action": "click", "element_index": 3})] * 20
    b, reg, llm = _looping_run(_calls(*specs), _ok)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0, verify_before_done=False, large_model=large)
    assert len([c for c in b.calls if c["action"] == "click"]) <= 2 * _SAME_INPUT_MAX + 20


async def test_many_real_fixes_each_re_tested_by_many_sends_are_never_capped():
    from glyph.agent.loop import run_agent
    specs = []
    for i in range(12):
        specs.append(("files", {"action": "write", "path": "game.js", "content": f"fix {i}"}))
        specs += [("browser", {"action": "press", "key": "ArrowRight"})] * 20
    b, reg, llm = _looping_run(_calls(*specs), _ok)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0, verify_before_done=False, large_model=True)
    assert len(b.calls) == 240


def test_a_write_that_leaves_the_file_as_it_was_says_so(tmp_path):
    import asyncio
    from glyph.builtin.tools import FilesArgs, FilesTool
    t = FilesTool()
    t.base_dir = str(tmp_path)
    run = lambda **a: asyncio.run(t.run(FilesArgs(**a)))
    assert "unchanged" not in run(action="write", path="a.js", content="one")
    assert run(action="write", path="a.js", content="one")["unchanged"] is True
    assert "unchanged" not in run(action="write", path="a.js", content="two")
    assert run(action="edit", path="a.js", find="two", replace="two")["unchanged"] is True


@pytest.mark.parametrize("large", [False, True])
async def test_a_rebuild_and_redeploy_that_changes_nothing_does_not_reopen_the_input_cap(large):
    from glyph.agent.loop import _SAME_INPUT_MAX, run_agent
    specs = []
    for _ in range(10):
        specs += [("shell", {"command": "npm run build 2>&1 | tee build.log"}),
                  ("shell", {"command": "mkdir -p public && cp -r dist/* public/"})]
        specs += [("browser", {"action": "press", "key": "ArrowRight"})] * 25
    b, reg, llm = _looping_run(_calls(*specs), _ok)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0, verify_before_done=False, large_model=large)
    assert len(b.calls) <= 2 * _SAME_INPUT_MAX


async def test_notes_through_the_shell_do_not_reopen_the_input_cap():
    from glyph.agent.loop import _SAME_INPUT_MAX, run_agent
    specs = []
    for i in range(30):
        specs.append(("shell", {"command": f"echo 'press {i * 20}: menu still closed' | tee -a NOTES.md"}))
        specs += [("browser", {"action": "press", "key": "Escape"})] * 20
    b, reg, llm = _looping_run(_calls(*specs), _ok)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0, verify_before_done=False)
    assert len(b.calls) <= 2 * _SAME_INPUT_MAX


@pytest.mark.parametrize("large", [False, True])
async def test_code_changed_through_the_shell_reopens_the_input_cap_each_time(large):
    from glyph.agent.loop import run_agent
    specs = []
    for i in range(12):
        specs.append(("shell", {"command": f"sed -i 's/speed = {i}/speed = {i + 1}/' app.js"}))
        specs += [("browser", {"action": "click", "element_index": 3})] * 20
    b, reg, llm = _looping_run(_calls(*specs), _ok)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0, verify_before_done=False, large_model=large)
    assert len(b.calls) == 240


async def test_the_same_build_after_each_real_fix_never_caps_the_re_test():
    from glyph.agent.loop import run_agent
    specs = []
    for i in range(12):
        specs += [("files", {"action": "write", "path": "app.js", "content": f"fix {i}"}),
                  ("shell", {"command": "npm run build 2>&1 | tee build.log"})]
        specs += [("browser", {"action": "press", "key": "ArrowRight"})] * 20
    b, reg, llm = _looping_run(_calls(*specs), _ok)
    await run_agent("x", llm, reg, lambda e: None, max_steps=0, verify_before_done=False, large_model=True)
    assert len(b.calls) == 240
