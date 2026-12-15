"""A message that asks for a clip, or names the router's video model, is shown `video` from the first
turn and told what that model is (2026-11-11: "use minimax h3 to create this: …" — the tool sat
behind find_tool, the message never said "video", and GLM wrote a prompt file instead of a clip)."""
from __future__ import annotations

import pytest

from glyph.media import discovery
from glyph.model_servers import ModelServer
from glyph.plugins.contract import RunFacts
from glyph.plugins.facts import asks_for_video
from glyph.plugins.video import PLUGIN

ON = dict(video_gen_on=True, registered=frozenset({"video"}))


@pytest.mark.parametrize("text, model, asks", [
    ("use minimax h3 to create this: A cinematic nighttime shot of a workshop", "MiniMax-H3", True),
    ("Lav det med MiniMax-H3", "MiniMax-H3", True),
    ("kan du lave et 5 sekunders klip af en biljagt", "", True),
    ("Kan du lave et videoklip hvor denne nisse kravler", "", True),
    ("make a short video of a lighthouse", "", True),
    ("render it as an mp4", "", True),
    ("Vil du skrive et script til en 10 minutters kortfilm?", "MiniMax-H3", False),
    ("fix the h3 heading on the landing page", "MiniMax-H3", False),
    ("", "MiniMax-H3", False),
])
def test_asks_for_video(text, model, asks):
    assert asks_for_video(text, model) is asks


def test_asked_shows_the_tool_and_names_the_model():
    f = RunFacts(**ON, asks_video=True, video_model="MiniMax-H3")
    assert PLUGIN.tools(None, f) == ["video"]
    [(name, text)] = PLUGIN.contributors(f)
    assert name == "video_hint" and "MiniMax-H3" in text and "`video`" in text


def test_not_asked_keeps_it_on_request_and_says_nothing():
    f = RunFacts(**ON, video_model="MiniMax-H3")
    assert PLUGIN.tools(None, f) == []
    assert PLUGIN.contributors(f) == []
    assert PLUGIN.on_request == ("video",)


def test_cached_model_reads_the_cache_only():
    discovery.reset()
    s = ModelServer(id="primary", name="Primary", base_url="http://r/v1")
    assert discovery.cached_model("video", [s]) is None
    discovery._cache[(s.id, s.base_url)] = discovery._Entry(checked=0.0, good=0.0,
                                                            models={"video": "MiniMax-H3"})
    assert discovery.cached_model("video", [s]) == "MiniMax-H3"
    discovery.reset()
