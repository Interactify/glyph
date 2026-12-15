import json
import pytest
from glyph.persistence.db import Database
from tests.backend.multirepo_fixture import build_multirepo


@pytest.fixture
async def srv(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "Media", root_dir="")
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    try:
        yield server, db, tmp_path
    finally:
        await db.close()


async def test_scan_needs_at_least_two_parts(srv):
    server, db, tmp_path = srv
    res = await server.run_integration_scan("p1")
    assert res["ok"] is False and "part" in res["error"]


async def test_scan_persists_outside_the_users_repo_and_reloads(srv):
    server, db, tmp_path = srv
    parts = build_multirepo(tmp_path / "code")
    for name, root in parts.items():
        await db.create_part("p1", name, str(root))

    res = await server.run_integration_scan("p1")
    assert res["ok"] and res["counts"]["matched"] > 0

    # written into Glyph's own project dir — the user's repos stay clean
    stored = json.loads((tmp_path / "app" / "p1" / "integrations_scan.json").read_text())
    assert stored["counts"] == res["counts"]
    for root in parts.values():
        assert not (root / "integrations_scan.json").exists()

    again = await server.get_integrations("p1")
    assert again["counts"] == res["counts"]


async def test_get_before_any_scan_is_empty_not_an_error(srv):
    server, db, tmp_path = srv
    res = await server.get_integrations("p1")
    assert res["ok"] and res["edges"] == []


async def test_scan_saves_its_proposals_into_the_proposal_store(srv):
    """Renamed to what it actually checks. It asserts ProposalStore.load() contains the findings —
    the FILE, not the board. Whether the board renders them is a frontend concern and is covered by
    ImprovePanel.test.tsx ('shows an integration proposal from the cross-repo scan'), which caught
    that CATEGORIES omitted 'integration' and filtered every one of them out."""
    server, db, tmp_path = srv
    from glyph.knowledge.improve import ProposalStore
    parts = build_multirepo(tmp_path / "code")
    for name, root in parts.items():
        await db.create_part("p1", name, str(root))

    res = await server.run_integration_scan("p1")
    assert res["ok"]
    store = ProposalStore(server.project_dir("p1"))
    saved = store.load()
    assert any(p.category == "integration" and p.status == "proposed" for p in saved)
    assert all(p.tier == "advisory" for p in saved if p.category == "integration")


async def test_a_dismissed_finding_stays_down_while_a_sibling_resurfaces(srv):
    """The property the rule_id fix in integration_scan.proposals() actually guarantees: dismissing
    one REAL, scan-produced proposal by its real id leaves a DIFFERENT real proposal from the same
    scan free to surface on the next scan, while the dismissed one stays down. A weaker assertion —
    'some integration proposal survives a re-scan' — would also pass if the dedup key collapsed the
    whole category onto one key, which is exactly the bug this guards against."""
    server, db, tmp_path = srv
    from glyph.knowledge.improve import ProposalStore
    parts = build_multirepo(tmp_path / "code")
    for name, root in parts.items():
        await db.create_part("p1", name, str(root))

    first = await server.run_integration_scan("p1")
    assert first["ok"]
    store = ProposalStore(server.project_dir("p1"))
    found = sorted((p for p in store.load() if p.category == "integration"), key=lambda p: p.id)
    # the fixture must produce at least two distinct findings to prove one dismissal doesn't touch
    # the other — the brief's own fixture yields two unused-producer + two orphan-consumer edges
    assert len(found) >= 2
    dismissed_id, sibling_id = found[0].id, found[1].id
    store.update(dismissed_id, status="dismissed")

    second = await server.run_integration_scan("p1")
    assert second["ok"]

    saved = {p.id: p for p in store.load() if p.category == "integration"}
    assert saved[dismissed_id].status == "dismissed"   # stayed down
    assert saved[sibling_id].status == "proposed"       # a different real finding resurfaced
    assert all(p.tier == "advisory" for p in saved.values())


async def test_the_scan_endpoint_takes_no_request_body_at_all(srv):
    """`run_artisan` was a Laravel-named question in front of a Scan button. Nothing replaces it:
    a diagnostic run that judges the command worth running runs it like any other command."""
    server, db, tmp_path = srv
    import inspect
    assert not hasattr(server, "IntegrationScanRequest")
    assert list(inspect.signature(server.run_integration_scan).parameters) == ["project_id"]


async def test_the_scan_endpoint_loads_a_stored_orientation_and_applies_it(srv):
    """Task 7's wiring line — `scan(roots, orientation=OrientationStore(...).load())` — is easy to
    under-deliver as a no-op import that never affects the result. Prove it functionally, the same
    way test_scan_with_orientation.py proves scan() itself honors an orientation: an unprefixed
    Laravel route only matches the site's `/api/jobs/{id}` call once an orientation declaring the
    `/api` prefix is saved through the orientation endpoint and a re-scan picks it up."""
    server, db, tmp_path = srv
    api, site = tmp_path / "code" / "api", tmp_path / "code" / "site"
    (api / "routes").mkdir(parents=True)
    (api / "routes" / "api.php").write_text(
        "<?php\nRoute::get('jobs/{id}', 'JobController@show');\n", encoding="utf-8")
    (site / "src").mkdir(parents=True)
    (site / "src" / "api.ts").write_text(
        "export async function getJob(id) {\n"
        "  return fetch(`/api/jobs/${id}`).then(r => r.json())\n"
        "}\n", encoding="utf-8")
    api_id = await db.create_part("p1", "api", str(api))
    await db.create_part("p1", "site", str(site))

    before = await server.run_integration_scan("p1")
    assert before["ok"]
    states_before = {e["canonical"]: e["state"] for e in before["edges"] if e["kind"] == "http"}
    assert states_before.get("/jobs/{}") == "unused-producer"
    assert states_before.get("/api/jobs/{}") == "orphan-consumer"

    saved = await server.put_orientation("p1", api_id, server.OrientationBody(
        path_prefixes=[{"files": "routes/api*.php", "prefix": "/api"}]))
    assert saved["ok"]

    after = await server.run_integration_scan("p1")
    assert after["ok"]
    matched = [e for e in after["edges"] if e["kind"] == "http" and e["state"] == "matched"]
    assert [e["canonical"] for e in matched] == ["/api/jobs/{}"]


async def test_a_scan_that_blows_up_returns_a_readable_error_not_a_500(srv, monkeypatch):
    server, db, tmp_path = srv
    parts = build_multirepo(tmp_path / "code")
    for name, root in parts.items():
        await db.create_part("p1", name, str(root))

    def explode(*a, **k):
        raise RuntimeError("disk went away")
    monkeypatch.setattr("glyph.improve.integration_scan.scan", explode)
    res = await server.run_integration_scan("p1")
    assert res["ok"] is False
    assert "disk went away" in res["error"] and res["edges"] == []
