"""Video generation through the model router, as one plugin package (glyph/plugins/packages.py).

The `video` tool, its one setting (`video_gen_enabled`), discovery of the server that serves video
(from its own /v1/models — nothing the person configures), and the per-server gate that keeps
Glyph's chat calls in Glyph's own queue while a render holds the server.
"""
from __future__ import annotations

from glyph.plugins.contract import Plugin, RunFacts


def _video_hint(f: RunFacts) -> list[tuple[str, str]]:
    """Only when the message asks for a clip (facts.asks_for_video). By name alone in find_tool's
    list, `video` was never connected to "use minimax h3 to create this" (2026-11-11): GLM read a
    project file of H3 prompts and wrote one more prompt file instead of rendering."""
    if not f.asks_video:
        return []
    m = f.video_model or "the video model"
    return [("video_hint",
             f"The person's model router renders video with {m}, through the `video` tool. When "
             f"they ask for a clip, or name {m}, make it with `video` and save the MP4 into the "
             f"project; writing a prompt for them to run elsewhere is not making the clip.")]


PLUGIN = Plugin(
    name="video",
    purpose="Make short videos (MP4) with the video model on your model router.",
    avoid_when=("not for a still image (use image); not for something code or CSS animation can do; "
                "each clip pauses the chat models on the same server for about a minute."),
    needs=(
        ("video generation is not turned on", lambda f: f.video_gen_on),
        ("the video tool is switched off for this project", lambda f: "video" not in f.disabled_tools),
        # Registered only once a server is not known to lack a video model (server.build_registry).
        ("no model server offers a video model", lambda f: "video" in f.registered),
    ),
    tools=lambda reg, f: ["video"] if f.asks_video else [],
    contributors=_video_hint,
    slot="after_run_directives",
    on_request=("video",),
)
