"""Video's lifespan work: the media watcher (glyph/media/lifecycle — it serves images too), and at
shutdown the video and image tools' own cleanups, which may still hold a server's gate."""
from __future__ import annotations

from glyph.media import lifecycle as _media


def startup(host) -> None:
    _media.startup(host)


async def shutdown(host) -> None:
    # First the tools' cleanups — a stopped call still following its render holds the gate — and
    # only then the media shutdown, which forgets which chat models are exclusive.
    from glyph.plugins.video import tool
    await tool.drain()
    from glyph.plugins.images import tool as image_tool
    await image_tool.drain()
    await _media.shutdown(host)
