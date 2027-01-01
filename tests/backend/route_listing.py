"""The app's routes, listed the same way whichever FastAPI is installed.

`app.routes` is not that list. Up to FastAPI 0.136 `include_router` copied each route into it; from
0.137 it holds one entry per included router instead, with no path of its own. The routes still
answer, but a test that walks `app.routes` no longer sees a plugin package's routes — and a test
that asserts a route is ABSENT passes without having looked. So no test reads `app.routes`; they
ask here."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any, NamedTuple

from fastapi import FastAPI, routing


class ListedRoute(NamedTuple):
    path: str
    methods: frozenset[str]          # empty for a websocket and a mount
    endpoint: Callable[..., Any] | None
    is_api: bool                     # an APIRoute: not the docs pages, a websocket or a mount


def app_routes(app: FastAPI) -> list[ListedRoute]:
    """Every route the app answers, in matching order, with the path a client asks for."""
    iter_contexts = getattr(routing, "iter_route_contexts", None)
    found = list(iter_contexts(app.routes)) if iter_contexts else list(app.routes)
    out = []
    for r in found:
        path = getattr(r, "path", None)
        # A route this cannot read would be a silent hole in every test that asks here.
        assert isinstance(path, str), f"cannot list {r!r}: FastAPI changed how it keeps routes"
        original = r.original_route if iter_contexts else r
        out.append(ListedRoute(path, frozenset(getattr(r, "methods", None) or ()),
                               getattr(r, "endpoint", None), isinstance(original, routing.APIRoute)))
    return out
