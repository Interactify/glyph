"""What `app_routes` promises the tests that ask it — on any FastAPI the project accepts."""
from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, FastAPI
from starlette.applications import Starlette

from tests.backend.route_listing import app_routes


def _app() -> FastAPI:
    app = FastAPI(openapi_url=None)
    inner, outer = APIRouter(), APIRouter()

    @app.get("/before")
    def before(): ...

    @inner.post("/leaf")
    def leaf(): ...

    @outer.websocket("/ws")
    async def ws(websocket): ...

    outer.include_router(inner, prefix="/inner")
    app.include_router(outer, prefix="/outer")

    @app.get("/after")
    def after(): ...

    app.mount("/ui", Starlette())
    return app


def test_an_included_routers_routes_are_listed_in_order_with_their_full_path():
    assert [(r.path, set(r.methods), r.is_api) for r in app_routes(_app())] == [
        ("/before", {"GET"}, True),
        ("/outer/ws", set(), False),
        ("/outer/inner/leaf", {"POST"}, True),
        ("/after", {"GET"}, True),
        ("/ui", set(), False)]


def test_a_listed_route_names_its_own_endpoint():
    leaf = next(r for r in app_routes(_app()) if r.path.endswith("/leaf"))
    assert leaf.endpoint.__name__ == "leaf"


def test_every_plugin_packages_routes_are_listed():
    from glyph import server
    from glyph.plugins import packages
    owners = {r.endpoint.__module__ for r in app_routes(server.app) if r.endpoint}
    wanted = {route.endpoint.__module__ for router in packages.routers() for route in router.routes}
    assert wanted and wanted <= owners


def test_no_test_walks_the_apps_own_list():
    """`app.routes` hides an included router's routes, so an absence test on it proves nothing."""
    here = Path(__file__).parent
    allowed = {here / "route_listing.py", Path(__file__)}
    offenders = [str(p.relative_to(here)) for p in sorted(here.rglob("*.py"))
                 if p not in allowed and re.search(r"\bapp\.routes\b", p.read_text(encoding="utf-8"))]
    assert offenders == []
