"""The atlas was a second copy of the code: a prose map that had to be maintained, could disagree
with what it described, and cost a model call per changed file to refresh. It is deleted; this is
the test that keeps it deleted.

The capability map and the two inference modules (component_infer, capability_infer) went the same
way, in a later task: component/capability inference both read the atlas's area summaries, so once
it was gone their Infer buttons could only ever refuse. Components themselves are kept — they are
written by the components phase of a project build and by hand in the panel — only inference and
the capability map went."""
import importlib

import pytest

from tests.backend.route_listing import app_routes


@pytest.mark.parametrize("mod", [
    "glyph.knowledge.atlas", "glyph.knowledge.atlas_project", "glyph.knowledge.atlas_tool",
    "glyph.knowledge.atlas_commit", "glyph.knowledge.atlas_summarize", "glyph.agent.atlas_refresh",
    "glyph.knowledge.capabilities", "glyph.improve.capability_infer", "glyph.improve.component_infer",
])
def test_the_modules_are_gone(mod):
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(mod)


def test_the_tool_is_not_registered():
    from glyph.builtin import builtin_tools
    assert "atlas_read" not in {m.name for m, _ in builtin_tools()}


def test_no_atlas_routes():
    from glyph.server import app
    assert not [r for r in app_routes(app) if "atlas" in r.path]


def test_no_capability_routes():
    from glyph.server import app
    assert not [r for r in app_routes(app) if "capabilit" in r.path]


def test_no_component_infer_route():
    from glyph.server import app
    assert not [r for r in app_routes(app) if r.path.endswith("/components/infer")]
