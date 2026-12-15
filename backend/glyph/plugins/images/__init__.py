"""Image generation, as one plugin package (glyph/plugins/packages.py).

The declaration, the OpenAI images client, the `image` tool, the `/api/images/status` route and the
one `image_gen_enabled` setting. The image comes from a model server's image model, found from its
own /v1/models (glyph/media) — since 2026-10-10 there is no local image server.
"""
from __future__ import annotations

from glyph.plugins.contract import Plugin

PLUGIN = Plugin(
    name="images",
    purpose="Generate images with a model server's image model.",
    avoid_when="Image generation is not turned on, or no model server offers an image model.",
    needs=(
        ("image generation is not turned on", lambda f: f.image_gen_on),
        # Distinct from "not installed": the probe case that proved they must not share a
        # reason — enabled AND installed, but the project's own toggle switched `image` off.
        ("the image tool is switched off for this project", lambda f: "image" not in f.disabled_tools),
        ("no model server offers an image model", lambda f: "image" in f.registered),
    ),
    tools=lambda reg, f: [],
    on_request=("image",),
)
