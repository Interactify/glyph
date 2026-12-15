"""`/api/images/status`: which image model on which model server the image tool would use right now
— read off the servers' own /v1/models, as `/api/video/status` is — and, once, the old local image
model's folder, which Glyph no longer uses and never deletes by itself."""
from __future__ import annotations

import asyncio
import os

from fastapi import APIRouter

from glyph import config, model_servers
from glyph.media import discovery, gate
from glyph.plugins.packages import host as _host   # the server that is RUNNING — never import it

router = APIRouter()


def _folder_bytes(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def leftover() -> dict | None:
    """The local image model's folder from before 2026-10-10 (venv + ~33 GB of weights), if it is
    still there: the person may delete it; Glyph says so and never does it itself."""
    path = os.path.join(config.GLYPH_HOME, "images")
    if not os.path.isdir(path):
        return None
    return {"path": path, "bytes": _folder_bytes(path)}


@router.get("/api/images/status")
async def images_status():
    settings = _host().LLM_SETTINGS
    out = {"enabled": bool(settings.get("image_gen_enabled")), "server": None, "model": None,
           "exclusive": False, "rendering": None}
    old = await asyncio.to_thread(leftover)       # tens of thousands of files: never on the loop
    if old is not None:
        out["leftover"] = old
    if not out["enabled"]:
        return out
    servers = model_servers.servers_from_settings(settings)
    found = await discovery.find("image", servers)
    if found is not None:
        out.update(server={"id": found.server.id, "name": found.server.name}, model=found.model,
                   exclusive=bool(found.exclusive), waiting_models=list(found.waiting_models),
                   rendering=gate.rendering(found.server.id))
    else:
        down = [s.name for s in discovery.unanswered(servers)]
        if down:
            out["unreachable"] = down
    return out
