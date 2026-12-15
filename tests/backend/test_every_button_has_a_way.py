"""What the Improve tab's instruction buttons did is still reachable in words.

"Decisions stay controls; instructions become tools" (memory `decisions-stay-controls`). The Advanced
block's buttons each sent the server off to do one thing; they went first (phase 6), and the whole
tab went on 2026-11-28 together with the rhythms (`survey`, `ideas`) and the work list
(`propose_improvements`) that only filled a board nobody can see now. What stays is the checks
themselves, asked for in words through `product_check` — and that each is one call away is checked.
"""
from __future__ import annotations

import json

import pytest

#: button label -> (the tool that does it in words, its product_check kind or None).
BUTTONS = {
    "Scan": ("product_check", "scan"),
    "Research": ("search", None),
    "Design review": ("product_check", "design"),
    "Audit site": ("product_check", "audit"),
    "Walk the site (UX)": ("product_check", "uxwalk"),
    "Test as user": ("product_check", "usertest"),
}


def test_every_product_check_kind_exists():
    from glyph.server import PRODUCT_CHECK_KINDS
    for label, (tool, kind) in BUTTONS.items():
        if kind:
            assert tool == "product_check" and kind in PRODUCT_CHECK_KINDS, label


def test_the_design_review_stand_in_runs_the_design_reviewer():
    """The UX walk reviews each route with the same visual reviewer the Design review button ran."""
    import inspect
    from glyph import server
    assert "make_design_reviewer" in inspect.getsource(server._uxwalk_core)


@pytest.mark.parametrize("repos", [1, 2])
async def test_every_tool_is_reachable_in_a_normal_run(db, tmp_path, monkeypatch, repos):
    """A plain chat on a project with a repository: each tool is exposed, or named by `find_tool`
    as one call away — measured on the real first model call."""
    from tests.backend.test_prompt_budget import _first_call
    _system, schemas, _bill = await _first_call(db, tmp_path, monkeypatch, repos=repos)
    exposed = {s.get("function", s).get("name") for s in schemas}
    find_tool = next(s.get("function", s) for s in schemas if s.get("function", s).get("name") == "find_tool")
    listing = json.dumps(find_tool)
    for label, (tool, _kind) in BUTTONS.items():
        assert tool in exposed or tool in listing, f"{label}: {tool} is not reachable"
