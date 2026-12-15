"""`/api/video/status` and the conversation's own copy of a clip, served with ranges.

The player is a <video> element: a browser seeks by asking for byte ranges, and a server that
answers every request with the whole file makes a clip unseekable (and Safari refuses to play it
at all). Starlette's FileResponse answers `Range` itself (206 + Content-Range, 416 when
unsatisfiable), so the route only validates the ids and finds the file.
"""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import FileResponse, Response

from glyph import model_servers
from glyph.persistence.videos import video_path
from glyph.plugins.packages import host as _host   # the server that is RUNNING — never import it
from glyph.media import discovery, gate

router = APIRouter()


@router.get("/api/video/status")
async def video_status():
    settings = _host().LLM_SETTINGS
    out = {"enabled": bool(settings.get("video_gen_enabled")), "server": None, "model": None,
           "exclusive": False, "rendering": None}
    if not out["enabled"]:
        return out
    servers = model_servers.servers_from_settings(settings)
    found = await discovery.find("video", servers)
    if found is not None:
        out.update(server={"id": found.server.id, "name": found.server.name}, model=found.model,
                   exclusive=bool(found.exclusive), waiting_models=list(found.waiting_models),
                   rendering=gate.rendering(found.server.id))
    else:
        # "serves no video" and "could not be asked" are different advice: the second is a wrong
        # address or a router that is off, and the screen must not tell that person to go buy a model.
        down = [s.name for s in discovery.unanswered(servers)]
        if down:
            out["unreachable"] = down
    return out


@router.get("/api/sessions/{session_id}/videos/{tool_id}.mp4")
async def get_video(session_id: str, tool_id: str):
    p = video_path(session_id, tool_id)
    if p is None:
        return Response(status_code=404)
    return FileResponse(str(p), media_type="video/mp4")
