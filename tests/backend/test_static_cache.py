"""The built frontend must serve index.html as no-cache (so a new build is always picked up)
while hashed /assets/* are immutable — fixes the recurring stale-frontend bug."""
import glob
import os

from fastapi.testclient import TestClient

from glyph import server


def test_index_html_is_no_cache():
    with TestClient(server.app) as client:
        r = client.get("/")
        # When the built frontend is present, "/" serves index.html with no-cache.
        if "text/html" in r.headers.get("content-type", ""):
            assert "no-cache" in r.headers.get("cache-control", "")


def test_hashed_assets_are_immutable():
    assets = glob.glob(os.path.join(server._DIST, "assets", "*.js")) if os.path.isdir(server._DIST) else []
    if not assets:
        return  # no built frontend in this environment — nothing to assert
    name = os.path.basename(assets[0])
    with TestClient(server.app) as client:
        r = client.get(f"/assets/{name}")
        assert r.status_code == 200
        assert "immutable" in r.headers.get("cache-control", "")
