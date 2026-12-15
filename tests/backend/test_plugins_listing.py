"""Every plugin shows its price (docs/harness.md, "Behaviours and plugins").

`GET /api/plugins?session_id=…` lists every declared plugin (glyph.plugins) for one session:
active ones first, priced in the bill's chars/4 estimate, inactive ones with a plain-words reason
built from their own active_when evidence — from the SAME facts a real run of this session would
compose from (`glyph.plugins.facts.gather_run_facts`), gathered side-effect free (no model call, no
provisioning).
"""
from fastapi.testclient import TestClient

from glyph import plugins, server

NAMES = [p.name for p in plugins.PLUGINS]
_ON_REQUEST_ONLY = {"github", "images", "browser"}   # tools=[] — priced only when fetched


def _client(monkeypatch, tmp_path):
    monkeypatch.setattr(server.config, "DB_PATH", str(tmp_path / "s.db"))
    monkeypatch.setattr(server.config, "GLYPH_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(server.config, "GLOBAL_DIR", str(tmp_path / "home"))
    # The plain baseline these rows assume, pinned: server.LLM_SETTINGS is process-wide, and a key
    # absent from this test's fresh DB is never reset by the lifespan — so another test's leaked
    # setting would otherwise read here as evidence (a GitHub credential, image generation on).
    monkeypatch.setitem(server.LLM_SETTINGS, "github_bot_token", "")
    monkeypatch.setitem(server.LLM_SETTINGS, "image_gen_enabled", False)
    return TestClient(server.app)


def _project_and_session(client, name="P", title="S"):
    pid = client.post("/api/projects", json={"name": name}).json()["id"]
    sid = client.post(f"/api/projects/{pid}/sessions", json={"title": title}).json()["id"]
    return pid, sid


# ── the listing shape ────────────────────────────────────────────────────────────────────────────

def test_the_listing_names_every_declared_plugin_in_order(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        _pid, sid = _project_and_session(client)
        rows = client.get(f"/api/plugins?session_id={sid}").json()["plugins"]
    assert [r["name"] for r in rows] == NAMES
    for r, p in zip(rows, plugins.PLUGINS):
        assert r["purpose"] == p.purpose
        assert r["avoid_when"] == p.avoid_when
        assert set(r) == {"name", "purpose", "avoid_when", "active", "reason", "tools",
                          "on_request_tools", "price", "price_when_fetched"}


def test_an_unknown_or_missing_session_id_still_answers_with_the_plain_facts(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        missing = client.get("/api/plugins?session_id=nobody").json()["plugins"]
        none_at_all = client.get("/api/plugins").json()["plugins"]
    assert [r["name"] for r in missing] == NAMES
    assert [r["name"] for r in none_at_all] == NAMES
    by = {r["name"]: r for r in missing}
    assert by["godot"]["active"] is False and by["godot"]["reason"]


# ── a plain session: almost everything inactive, each with a reason ────────────────────────────────

def test_a_plain_session_has_almost_everything_inactive_with_a_plain_words_reason(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        _pid, sid = _project_and_session(client)
        rows = client.get(f"/api/plugins?session_id={sid}").json()["plugins"]
    by = {r["name"]: r for r in rows}
    for name in ("godot", "engine_gateway", "code", "skills", "github", "images"):
        assert by[name]["active"] is False, name
        assert isinstance(by[name]["reason"], str) and by[name]["reason"], name
        assert by[name]["price"] == 0, name
        assert by[name]["tools"] == [], name
        assert by[name]["price_when_fetched"] == 0, name
    # the browser tool is registered by default (not gated behind a switch), so it is active —
    # entirely on request, so it costs nothing per turn but says what fetching it would cost.
    assert by["browser"]["active"] is True
    assert by["browser"]["reason"] == ""
    assert by["browser"]["tools"] == []
    assert by["browser"]["on_request_tools"] == ["browser"]
    assert by["browser"]["price"] == 0
    assert by["browser"]["price_when_fetched"] > 0


def test_the_reason_names_the_missing_evidence_not_a_generic_line(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        _pid, sid = _project_and_session(client)
        rows = client.get(f"/api/plugins?session_id={sid}").json()["plugins"]
    by = {r["name"]: r["reason"] for r in rows}
    assert "godot" in by["godot"].lower() or "engine" in by["godot"].lower()
    assert "engine" in by["engine_gateway"].lower()
    assert "working dir" in by["code"].lower() or "work" in by["code"].lower()
    assert "skill" in by["skills"].lower()
    assert "github" in by["github"].lower() or "credential" in by["github"].lower()
    assert "image" in by["images"].lower()
    # every reason is distinct — no shared boilerplate line
    assert len(set(by.values())) == len(by)


# ── active plugins: priced, bringing their tools ────────────────────────────────────────────────

async def test_a_godot_project_prices_the_godot_plugin_and_the_engine_hint(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        pid, sid = _project_and_session(client)
        work = tmp_path / "game"
        work.mkdir()
        (work / "project.godot").write_text("")
        await server.app.state.db.set_session_working_dir(sid, str(work))
        rows = client.get(f"/api/plugins?session_id={sid}").json()["plugins"]
    by = {r["name"]: r for r in rows}
    assert by["godot"]["active"] is True and by["godot"]["reason"] == ""
    assert "godot" in by["godot"]["tools"]
    assert by["godot"]["price"] > 0
    # code is active too — any working dir is evidence, and a Godot dir is still a working dir
    assert by["code"]["active"] is True and by["code"]["tools"] == ["code_search"]
    assert by["code"]["price"] > 0
    # the gateway plugin is active for any detected engine (it reaches the engine's own tools
    # through MCP), but says nothing here — Godot's hint is the godot plugin's, not its own
    assert by["engine_gateway"]["active"] is True
    assert by["engine_gateway"]["price"] == 0     # no MCP server connected: nothing to expose


def test_a_github_credential_activates_the_github_plugin_only_when_fetched(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        _pid, sid = _project_and_session(client)
        monkeypatch.setitem(server.LLM_SETTINGS, "github_bot_token", "t0k3n")
        rows = client.get(f"/api/plugins?session_id={sid}").json()["plugins"]
    by = {r["name"]: r for r in rows}
    assert by["github"]["active"] is True and by["github"]["reason"] == ""
    assert by["github"]["tools"] == []                      # nothing shown before the first turn
    assert by["github"]["on_request_tools"] == ["github"]
    assert by["github"]["price"] == 0                       # nothing per turn while merely active
    assert by["github"]["price_when_fetched"] > 0            # what fetching it would cost


def test_images_needs_the_setting_on_and_the_tool_registered(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        _pid, sid = _project_and_session(client)
        rows_off = client.get(f"/api/plugins?session_id={sid}").json()["plugins"]
        monkeypatch.setitem(server.LLM_SETTINGS, "image_gen_enabled", True)
        rows_on = client.get(f"/api/plugins?session_id={sid}").json()["plugins"]
    off = {r["name"]: r for r in rows_off}["images"]
    on = {r["name"]: r for r in rows_on}["images"]
    assert off["active"] is False and "not turned on" in off["reason"].lower()
    assert on["active"] is True and on["reason"] == ""
    assert on["on_request_tools"] == ["image"]
    assert on["price_when_fetched"] > 0


def test_a_project_toggle_switched_off_gives_the_specific_reason_not_installed(monkeypatch, tmp_path):
    """The probe case (I1): on AND registered, but the project's own toggle switched `image` off —
    that must read as "switched off for this project", not "no model server offers an image model"."""
    with _client(monkeypatch, tmp_path) as client:
        pid, sid = _project_and_session(client)
        monkeypatch.setitem(server.LLM_SETTINGS, "image_gen_enabled", True)
        client.patch("/api/tools", json={"project_id": pid, "name": "image", "enabled": False})
        rows = client.get(f"/api/plugins?session_id={sid}").json()["plugins"]
    images = {r["name"]: r for r in rows}["images"]
    assert images["active"] is False
    assert images["reason"] == "the image tool is switched off for this project"


# ── the listing must not disagree with a real run (I3) ─────────────────────────────────────────────

def test_a_plan_mode_session_does_not_offer_browser_or_image_as_fetchable(monkeypatch, tmp_path):
    """PLAN_MODE_BLOCKED denies `browser` (and `image`) to a real run of a plan-mode session — a
    listing that ignored run-kind blocking used to offer `browser` as one `find_tool` away anyway."""
    with _client(monkeypatch, tmp_path) as client:
        _pid, sid = _project_and_session(client)
        rows_before = client.get(f"/api/plugins?session_id={sid}").json()["plugins"]
        client.post(f"/api/sessions/{sid}/plan-mode", json={"enabled": True})
        rows_after = client.get(f"/api/plugins?session_id={sid}").json()["plugins"]
    before = {r["name"]: r for r in rows_before}["browser"]
    after = {r["name"]: r for r in rows_after}["browser"]
    assert before["active"] is True and before["on_request_tools"] == ["browser"]
    assert after["active"] is False and after["reason"]
    assert after["on_request_tools"] == [] and after["price_when_fetched"] == 0


async def test_a_review_session_does_not_offer_github_as_fetchable(monkeypatch, tmp_path):
    """REVIEW_BLOCKED denies `github` (among others) to a real review run — same disagreement as
    plan mode, a different run kind (session `kind=` is not settable via the sessions API, so this
    one is seeded directly through the db)."""
    with _client(monkeypatch, tmp_path) as client:
        monkeypatch.setitem(server.LLM_SETTINGS, "github_bot_token", "t0k3n")
        await server.app.state.db.create_project("p1", "P")
        await server.app.state.db.create_session("s1", "p1", "S", kind="normal")
        await server.app.state.db.create_session("s2", "p1", "S2", kind="review")
        normal = {r["name"]: r for r in
                 client.get("/api/plugins?session_id=s1").json()["plugins"]}["github"]
        review = {r["name"]: r for r in
                 client.get("/api/plugins?session_id=s2").json()["plugins"]}["github"]
    assert normal["active"] is True and normal["on_request_tools"] == ["github"]
    # the credential still exists (active stays True — that evidence has not changed), but the
    # review run's own registry never held `github` in the first place (REVIEW_BLOCKED), so there
    # is nothing there to fetch (M2: a row names only what the registry actually holds)
    assert review["active"] is True and review["on_request_tools"] == []
    assert review["price_when_fetched"] == 0


# ── the release gap: absent with one repository, fetchable with two ─────────────────────────────

async def _with_parts(pid, tmp_path, n):
    for i in range(n):
        d = tmp_path / f"part{i}"
        d.mkdir()
        await server.app.state.db.create_part(pid, f"part{i}", str(d))


async def test_a_one_repository_project_lists_the_release_gap_inactive_with_its_count(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        pid, sid = _project_and_session(client)
        await _with_parts(pid, tmp_path, 1)
        rows = client.get(f"/api/plugins?session_id={sid}").json()["plugins"]
    rg = {r["name"]: r for r in rows}["release_gap"]
    assert rg["active"] is False
    assert rg["reason"] == "the project has 1 repository; the release gap needs two"
    assert rg["price"] == 0 and rg["price_when_fetched"] == 0
    assert rg["tools"] == [] and rg["on_request_tools"] == []


async def test_a_two_repository_project_lists_the_release_gap_fetchable_on_request(monkeypatch, tmp_path):
    with _client(monkeypatch, tmp_path) as client:
        pid, sid = _project_and_session(client)
        await _with_parts(pid, tmp_path, 2)
        rows = client.get(f"/api/plugins?session_id={sid}").json()["plugins"]
    rg = {r["name"]: r for r in rows}["release_gap"]
    assert rg["active"] is True and rg["reason"] == ""
    assert rg["tools"] == []                        # nothing exposed up front: no per-turn price
    assert rg["price"] == 0
    assert rg["on_request_tools"] == ["release_gap"]
    assert rg["price_when_fetched"] > 0             # the registry the listing built holds the tool


async def test_the_listing_registry_leaves_the_release_gap_out_with_one_repository(monkeypatch, tmp_path):
    """Off means absent in the listing's registry too — the same `facts_and_registry` a run uses."""
    with _client(monkeypatch, tmp_path) as client:
        pid, sid = _project_and_session(client)
        await _with_parts(pid, tmp_path, 1)
        facts, reg = await server.app.state.engine.facts_and_registry(sid, track=False)
        assert facts.parts == 1 and reg.get("release_gap") is None
        d = tmp_path / "second"
        d.mkdir()
        await server.app.state.db.create_part(pid, "second", str(d))
        facts, reg = await server.app.state.engine.facts_and_registry(sid, track=False)
        assert facts.parts == 2 and reg.get("release_gap") is not None
