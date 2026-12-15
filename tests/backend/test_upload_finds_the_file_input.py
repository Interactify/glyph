"""An upload reaches the page's file input without waiting for a file chooser when it can.

The live container check failed its upload with `Timeout 8000ms exceeded while waiting for event
"filechooser"`. It looked like the container's remote, headful Chromium never sends the chooser
event; it does (the live test's styled-button step proves it). The index it uploaded to was the
page's "get the file" DOWNLOAD link, because the read showed the file input as
`{'role': 'input', 'name': ''}`, with nothing saying it takes a file. A model reading that list
has the same problem. So:

- the read marks an input's type (`type: file`), so the right element can be picked;
- an upload to a label, or to a drop zone that holds one file input, sets that input's files
  directly (`set_input_files`, which Playwright streams to a remote browser too) instead of
  clicking and hoping a chooser opens;
- an element that opens no chooser gets an error that names the page's file input.

Fakes only: no Playwright driver, no Chromium. The fake page implements `is_closed()`, because
without it the tool reads the page as closed (memory: fake-page-reads-as-closed).
"""
from __future__ import annotations

import pytest

from glyph.tools.browser import BrowserArgs, BrowserTool


class ChooserTimeout(Exception):
    pass


class FakeChooserWait:
    """`page.expect_file_chooser(...)` when no chooser ever opens: the block runs, then it times out."""

    def __init__(self, page):
        self.page = page

    async def __aenter__(self):
        self.page.chooser_waits += 1
        return self

    async def __aexit__(self, *exc):
        if exc[0] is None:
            raise ChooserTimeout('Timeout 8000ms exceeded while waiting for event "filechooser"')
        return False


class FakePage:
    def __init__(self):
        self.url = "http://127.0.0.1:9/files"
        self.chooser_waits = 0

    def is_closed(self):
        return False

    def expect_file_chooser(self, timeout=None):
        return FakeChooserWait(self)

    async def wait_for_timeout(self, ms):
        pass


class FakeJSHandle:
    def __init__(self, element):
        self.element = element

    def as_element(self):
        return self.element

    async def dispose(self):
        pass


class FakeElement:
    """An element: a file input, or something that holds or labels one (`resolves_to`)."""

    def __init__(self, name, *, file_input=False, resolves_to=None):
        self.name = name
        self.file_input = file_input
        self.resolves_to = resolves_to if resolves_to is not None else (self if file_input else None)
        self.files: list = []
        self.clicks = 0

    async def evaluate(self, js, *a):
        return self.file_input

    async def evaluate_handle(self, js, *a):
        return FakeJSHandle(self.resolves_to)

    async def set_input_files(self, files, timeout=None):
        if not self.file_input:
            raise Exception("Error: Node is not an HTMLInputElement")
        self.files.append(files)

    async def click(self, timeout=None, **kw):
        self.clicks += 1


def _tool(tmp_path, handles) -> BrowserTool:
    (tmp_path / "up.txt").write_text("hello")
    tool = BrowserTool()
    tool.base_dir = str(tmp_path)
    tool._page = FakePage()
    tool._handles = list(handles)
    return tool


async def test_a_file_input_is_set_directly(tmp_path):
    field = FakeElement("input", file_input=True)
    tool = _tool(tmp_path, [field])
    res = await tool._upload(BrowserArgs(action="upload", element_index=0, path="up.txt"))
    assert res["ok"] is True, res
    assert field.files == [str(tmp_path / "up.txt")]
    assert tool._page.chooser_waits == 0


@pytest.mark.parametrize("what", ["a label for the input", "a drop zone holding the input"])
async def test_an_element_that_holds_or_labels_a_file_input_sets_that_input(tmp_path, what):
    field = FakeElement("input", file_input=True)
    target = FakeElement(what, resolves_to=field)
    tool = _tool(tmp_path, [target, field])
    res = await tool._upload(BrowserArgs(action="upload", element_index=0, path="up.txt"))
    assert res["ok"] is True, res
    assert field.files == [str(tmp_path / "up.txt")], "the input the element stands for gets the file"
    assert tool._page.chooser_waits == 0 and target.clicks == 0, "no click, no wait for a chooser"


async def test_a_styled_button_still_opens_the_chooser(tmp_path):
    button = FakeElement("Attach")
    tool = _tool(tmp_path, [button])
    res = await tool._upload(BrowserArgs(action="upload", element_index=0, path="up.txt"))
    assert tool._page.chooser_waits == 1 and button.clicks == 1, "the fallback is the file chooser"
    assert res["ok"] is False and "filechooser" in res["error"]


async def test_an_element_that_opens_no_chooser_names_the_file_input(tmp_path):
    link = FakeElement("get the file")
    field = FakeElement("input", file_input=True)
    tool = _tool(tmp_path, [link, FakeElement("Home"), field])
    res = await tool._upload(BrowserArgs(action="upload", element_index=0, path="up.txt"))
    assert res["ok"] is False
    assert "element 2" in res["error"] and "file input" in res["error"], res["error"]
    assert field.files == [], "the tool does not guess another element on its own"
