"""The per-project journey config (surface + account a run is pointed at), empty by default, in the
shape project_gauntlet already proves — and the run button's one dangerous edge:
`replace_audit_kind("journey", [])` DELETES that kind's proposed findings, so a run that verified
nothing must not be allowed to write.

No enable switch any more (Task 8): every project's autonomous shift now attempts its declared
journeys unconditionally, and a project with none declared is not misconfigured (`journeys/model.py`)
— it simply has nothing to run. `_JOURNEY_COLS` in persistence/db.py stopped naming the `enabled`
column; the column itself stays in the table (an unused default-0 INTEGER) rather than a migration
reaching back to drop it.

The endpoint tests substitute `_journey_run_all` (the browser + tmux + docker orchestration, whose
pieces are already covered by test_journey_run / test_journey_collect / test_journey_carrier) so
what is exercised here is the endpoint's OWN logic: surface resolution, the write guard, and the
shape the frontend reads. The harness idiom — a synchronous `TestClient(app)`, the project created
inline, `asyncio.run` to reach the DB — is test_surfaces_capabilities.py's."""
import asyncio
import json
import os

from fastapi.testclient import TestClient

from glyph import server
from glyph.journeys.run import JourneyResult
from glyph.server import app


async def test_journeys_config_is_empty_by_default(db):
    cfg = await db.get_journeys("p1")
    assert cfg["surface_name"] == "" and cfg["account"] == ""
    assert "enabled" not in cfg


async def test_set_journeys_is_a_partial_update(db):
    await db.set_journeys("p1", account="visitor")
    await db.set_journeys("p1", surface_name="admin")
    cfg = await db.get_journeys("p1")
    assert cfg["account"] == "visitor" and cfg["surface_name"] == "admin"


async def test_clearing_what_glyph_learned_clears_the_journey_config(db):
    """`clear_project_learning` is one of THREE delete sites a new per-project table has to reach.
    Rejects the fix that only adds the table to `purge_repo_state`."""
    await db.create_project("p1", "P")
    await db.set_journeys("p1", surface_name="admin")
    await db.clear_project_learning("p1")
    assert (await db.get_journeys("p1"))["surface_name"] == ""


async def test_purging_a_repo_clears_the_journey_config(db):
    """Re-adding a repo must not resurrect a surface/account the operator pointed the old one at."""
    await db.create_project("github__a__b", "a/b")
    await db.set_journeys("github__a__b", surface_name="admin")
    await db.purge_repo_state("a__b", "github__a__b")
    assert (await db.get_journeys("github__a__b"))["surface_name"] == ""


# --- the endpoints ---------------------------------------------------------

def _project(client, root: str) -> str:
    pid = client.post("/api/projects", json={"name": "P", "root_dir": root}).json()["id"]
    client.put(f"/api/projects/{pid}/surfaces", json={
        "surfaces": [{"name": "app", "url": "http://localhost:3000"}], "accounts": []})
    return pid


def _journey_file(root: str) -> None:
    d = os.path.join(root, ".glyph", "journeys")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "render.yaml"), "w", encoding="utf-8") as fh:
        fh.write("name: render\nparts: [api]\nsteps:\n  - goto: /\n")


def _proposals(pid: str) -> list[dict]:
    with open(os.path.join(server.project_dir(pid), "improve", "proposals.json"),
              encoding="utf-8") as fh:
        return json.load(fh)["proposals"]


def test_the_config_round_trips_through_the_api(tmp_path):
    with TestClient(app) as client:
        pid = _project(client, str(tmp_path))
        assert client.get(f"/api/projects/{pid}/journeys").json()["surface_name"] == ""
        res = client.put(f"/api/projects/{pid}/journeys", json={"surface_name": "app"}).json()
        assert res["ok"] is True and res["surface_name"] == "app"
        assert client.get(f"/api/projects/{pid}/journeys").json()["surface_name"] == "app"


def test_a_run_that_verified_nothing_leaves_the_previous_findings_alone(tmp_path, monkeypatch):
    """The trap. `replace_audit_kind("journey", [])` deletes every proposed journey finding, so an
    unverifiable run — the dev environment was down, no carrier was found — must not write at all.

    Rejects the plausible wrong fix of calling `replace_audit_kind` with whatever
    `findings_to_proposals` returned: that is `[]` for an unverifiable run, and the board is wiped
    by the very outage the operator is already dealing with."""
    async def _nothing(project_id, surface, accounts, journeys):
        return [JourneyResult(name="render", state="unverifiable", reasons=["could not load"])]

    async def _broken(project_id, surface, accounts, journeys):
        return [JourneyResult(name="render", state="red", carrier="4711",
                              reasons=["step 1: part 'api' never saw '4711'"])]

    with TestClient(app) as client:
        pid = _project(client, str(tmp_path))
        _journey_file(str(tmp_path))

        monkeypatch.setattr(server, "_journey_run_all", _broken)
        first = client.post(f"/api/projects/{pid}/journeys/run").json()
        assert first["ok"] is True and first["found"] == 1
        assert [p["id"] for p in _proposals(pid)]

        monkeypatch.setattr(server, "_journey_run_all", _nothing)
        second = client.post(f"/api/projects/{pid}/journeys/run").json()
        assert second["ok"] is False and "verif" in second["error"]
        # The finding from the run that DID reach the stack is still there.
        assert [p["source"]["audit_kind"] for p in _proposals(pid)] == ["journey"]


def test_the_refusal_that_is_not_a_failure_is_named_rather_than_phrased(tmp_path, monkeypatch):
    """"No journeys declared" is the one refusal a caller must treat gently — every project starts
    there — and it was told apart from a real outage by matching the prose of `error`
    (`/^no journeys declared/`, JourneyBar.tsx). Nothing on this side enforced that sentence, so a
    reworded error silently becomes an outage, and — the direction that actually costs something —
    an outage that happens to phrase itself that way becomes "nothing here yet".

    A named code is a contract; a sentence is prose that someone will improve. Both codes are pinned
    here, because the value of the first is entirely in the second being different."""
    async def _never(project_id, surface, accounts, journeys):
        raise AssertionError("must not drive a browser for a project with no journeys")

    async def _unverifiable(project_id, surface, accounts, journeys):
        return [JourneyResult(name="render", state="unverifiable", reasons=["could not load"])]

    with TestClient(app) as client:
        pid = _project(client, str(tmp_path))
        monkeypatch.setattr(server, "_journey_run_all", _never)
        nothing = client.post(f"/api/projects/{pid}/journeys/run").json()
        assert nothing["ok"] is False
        assert nothing.get("code") == "no-journeys", nothing

        _journey_file(str(tmp_path))
        monkeypatch.setattr(server, "_journey_run_all", _unverifiable)
        outage = client.post(f"/api/projects/{pid}/journeys/run").json()
        assert outage["ok"] is False
        assert outage.get("code") == "nothing-verified", outage


def test_a_project_with_no_journey_file_is_told_so_and_writes_nothing(tmp_path, monkeypatch):
    """A project that never wrote a journey is not misconfigured (model.py) — but it is also not a
    clean run, and treating it as one would let an empty `.glyph/journeys/` erase the board."""
    called = {"n": 0}

    async def _never(project_id, surface, accounts, journeys):
        called["n"] += 1
        return []

    monkeypatch.setattr(server, "_journey_run_all", _never)
    with TestClient(app) as client:
        pid = _project(client, str(tmp_path))
        res = client.post(f"/api/projects/{pid}/journeys/run").json()
        assert res["ok"] is False and "journey" in res["error"]
        assert called["n"] == 0
        assert not os.path.exists(
            os.path.join(server.project_dir(pid), "improve", "proposals.json"))


def test_a_run_needs_a_surface(tmp_path, monkeypatch):
    """Never read `projects.preview_url` directly: `_surface_for` is the one resolver, and its
    refusal is HTTP 200 with an error the operator can act on."""
    monkeypatch.setattr(server, "_journey_run_all", None)     # must not be reached
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "P", "root_dir": str(tmp_path)}).json()["id"]
        _journey_file(str(tmp_path))
        res = client.post(f"/api/projects/{pid}/journeys/run").json()
        assert res["ok"] is False and "Dev env" in res["error"]


def test_the_configured_surface_name_is_the_one_a_run_uses(tmp_path, monkeypatch):
    """A project can present several surfaces; the toggle says which one the journeys belong to.
    Rejects an implementation that always takes `_surface_for("")`'s first surface."""
    seen = {}

    async def _capture(project_id, surface, accounts, journeys):
        seen["url"] = surface.url
        return [JourneyResult(name="render", state="green")]

    monkeypatch.setattr(server, "_journey_run_all", _capture)
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "P", "root_dir": str(tmp_path)}).json()["id"]
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [{"name": "app", "url": "http://localhost:3000"},
                         {"name": "admin", "url": "http://localhost:3001"}], "accounts": []})
        client.put(f"/api/projects/{pid}/journeys", json={"surface_name": "admin"})
        _journey_file(str(tmp_path))

        res = client.post(f"/api/projects/{pid}/journeys/run").json()
        assert res["ok"] is True and seen["url"] == "http://localhost:3001"


def test_a_green_run_replaces_the_previous_findings(tmp_path, monkeypatch):
    """The other half of the guard: a run that DID verify and found nothing must clear the stale
    red, or a fixed journey stays on the board forever."""
    async def _broken(project_id, surface, accounts, journeys):
        return [JourneyResult(name="render", state="red", reasons=["never saw it"])]

    async def _fixed(project_id, surface, accounts, journeys):
        return [JourneyResult(name="render", state="green")]

    with TestClient(app) as client:
        pid = _project(client, str(tmp_path))
        _journey_file(str(tmp_path))
        monkeypatch.setattr(server, "_journey_run_all", _broken)
        client.post(f"/api/projects/{pid}/journeys/run")
        monkeypatch.setattr(server, "_journey_run_all", _fixed)
        res = client.post(f"/api/projects/{pid}/journeys/run").json()
        assert res["ok"] is True and res["found"] == 0
        assert _proposals(pid) == []


def test_a_partly_unverifiable_run_reports_what_it_could_not_check(tmp_path, monkeypatch):
    """The mixed run — one journey verified, the rest not reached — which is the common real case
    and the one the response could not express at all.

    `should_write` is satisfied by the single green, so the run writes and answers `ok: True` with
    `found == 0`: byte for byte the answer a run in which EVERY journey held gives. That is the one
    thing this capability may never say. Every other layer keeps the two apart — `ScanRun`'s
    ran/failed split, the `TimedOut` sentinel, `run.py`'s three-way outcome, `should_write`'s own
    guard — so the response has to carry the distinction too, or the last reader of it has nothing
    to tell them apart WITH."""
    async def _mixed(project_id, surface, accounts, journeys):
        return [JourneyResult(name="render", state="green"),
                JourneyResult(name="checkout", state="unverifiable",
                              reasons=["step 2: could not load — ECONNREFUSED"]),
                JourneyResult(name="signup", state="unverifiable",
                              reasons=["no carrier was found"])]

    monkeypatch.setattr(server, "_journey_run_all", _mixed)
    with TestClient(app) as client:
        pid = _project(client, str(tmp_path))
        _journey_file(str(tmp_path))
        res = client.post(f"/api/projects/{pid}/journeys/run").json()
        assert res["ok"] is True and res["found"] == 0
        # Not "did anything break" but "how much of this run happened at all".
        assert res.get("held") == 1, res
        assert [u["name"] for u in res.get("unverified") or []] == ["checkout", "signup"], res
        assert "ECONNREFUSED" in (res["unverified"][0]["reason"] or ""), res


def test_a_wholly_green_run_reports_nothing_left_unchecked(tmp_path, monkeypatch):
    """The other side of the same field, and what makes the one above worth reading: `unverified`
    empty is the ONLY thing that earns the clean-run wording, so it must actually be empty when the
    run was clean — a field that is always populated tells nobody anything."""
    async def _all_green(project_id, surface, accounts, journeys):
        return [JourneyResult(name="render", state="green"),
                JourneyResult(name="checkout", state="green")]

    monkeypatch.setattr(server, "_journey_run_all", _all_green)
    with TestClient(app) as client:
        pid = _project(client, str(tmp_path))
        _journey_file(str(tmp_path))
        res = client.post(f"/api/projects/{pid}/journeys/run").json()
        assert res["ok"] is True and res["found"] == 0
        assert res.get("held") == 2, res
        assert (res.get("unverified") or []) == [], res


def _with_two_accounts(client, root: str) -> str:
    pid = client.post("/api/projects", json={"name": "P", "root_dir": root}).json()["id"]
    client.put(f"/api/projects/{pid}/surfaces", json={
        "surfaces": [{"name": "app", "url": "http://localhost:3000", "account": "visitor"}],
        "accounts": [{"name": "visitor", "username": "v", "password": "p"},
                     {"name": "internal-admin", "username": "a", "password": "p"}]})
    _journey_file(root)
    return pid


def test_the_configured_account_is_the_one_a_run_signs_in_as(tmp_path, monkeypatch):
    """The switch stores an account so journeys can run as someone the SURFACE does not name — the
    spec's own example journey runs `as: internal-admin` against a surface a visitor sees.

    Rejects storing it and never reading it, which is what shipped: under that the run signs in as
    the surface's own account, every `read_page` lookup lands on a page the journey does not
    describe, each journey comes back unverifiable, and — because an unverifiable run correctly
    refuses to write — the operator gets an unchanged board, shift after shift, from a setting the
    UI confirms is configured."""
    seen = {}

    async def _capture(project_id, surface, accounts, journeys):
        seen["account"] = surface.account
        return [JourneyResult(name="render", state="green")]

    monkeypatch.setattr(server, "_journey_run_all", _capture)
    with TestClient(app) as client:
        pid = _with_two_accounts(client, str(tmp_path))
        client.put(f"/api/projects/{pid}/journeys", json={"account": "internal-admin"})
        assert client.post(f"/api/projects/{pid}/journeys/run").json()["ok"] is True
        assert seen["account"] == "internal-admin"


def test_the_surfaces_own_account_is_what_a_run_uses_when_the_switch_names_none(tmp_path, monkeypatch):
    """The switch OVERRIDES; it does not replace. Rejects reading `cfg["account"]` unconditionally,
    which signs a journey out of every surface that carries its own account."""
    seen = {}

    async def _capture(project_id, surface, accounts, journeys):
        seen["account"] = surface.account
        return [JourneyResult(name="render", state="green")]

    monkeypatch.setattr(server, "_journey_run_all", _capture)
    with TestClient(app) as client:
        pid = _with_two_accounts(client, str(tmp_path))
        assert client.post(f"/api/projects/{pid}/journeys/run").json()["ok"] is True
        assert seen["account"] == "visitor"


def test_the_shift_runs_declared_journeys_with_no_switch_to_flip(tmp_path, monkeypatch):
    """The defect Task 8 removes: a project that declared a journey and never touched
    `/api/projects/{id}/journeys` at all — there is nothing left to touch — still gets it run on
    the shift. Before, `enabled` defaulted to 0 and this project's journey would never run."""
    ran = {"n": 0}

    async def _capture(project_id, surface, accounts, journeys):
        ran["n"] += 1
        return [JourneyResult(name="render", state="green")]

    monkeypatch.setattr(server, "_journey_run_all", _capture)
    with TestClient(app) as client:
        pid = _project(client, str(tmp_path))
        _journey_file(str(tmp_path))
        asyncio.run(server._autopilot_journey_refill(pid))
        assert ran["n"] == 1


def test_the_shift_stays_silent_with_no_journeys_declared(tmp_path, monkeypatch):
    """The other half of removing the switch: with no switch to keep a bare project quiet, the
    early "nothing declared" check has to do that job instead — and it must do it before ever
    asking for a surface, or a project with neither would log a spurious "no surface" line on
    every shift forever."""
    async def _never(project_id, surface, accounts, journeys):
        raise AssertionError("must not drive a browser for a project with no journeys")

    monkeypatch.setattr(server, "_journey_run_all", _never)
    with TestClient(app) as client:
        pid = client.post("/api/projects", json={"name": "P", "root_dir": str(tmp_path)}).json()["id"]
        asyncio.run(server._autopilot_journey_refill(pid))  # must not raise


def test_the_shift_signs_in_as_the_configured_account_too(tmp_path, monkeypatch):
    """The autonomous half reads the same config — and it is the half nobody is watching, so a
    button that honours the account and a shift that does not is the worst of the two."""
    seen = {}

    async def _capture(project_id, surface, accounts):
        seen["account"] = surface.account
        return [], True, ""

    monkeypatch.setattr(server, "_journeys_core", _capture)
    with TestClient(app) as client:
        pid = _with_two_accounts(client, str(tmp_path))
        client.put(f"/api/projects/{pid}/journeys", json={"account": "internal-admin"})
        asyncio.run(server._autopilot_journey_refill(pid))
        assert seen["account"] == "internal-admin"


def test_an_account_this_project_does_not_have_is_refused_at_the_switch(tmp_path):
    """Refused now rather than at 3am, for the reason the surface name already is: an account name
    that matches nothing makes every autonomous run sign in as nobody, and the only symptom is a
    journey that quietly cannot verify anything."""
    with TestClient(app) as client:
        pid = _with_two_accounts(client, str(tmp_path))
        res = client.put(f"/api/projects/{pid}/journeys", json={"account": "internal-admn"}).json()
        assert res["ok"] is False and "internal-admn" in res["error"]
        assert client.get(f"/api/projects/{pid}/journeys").json()["account"] == ""


def test_the_config_names_the_journeys_there_are(tmp_path):
    """A recording is made of ONE named journey (`observe/run?journey=…`), so a screen that offers
    the button has to know which names exist — and a person asked to type one gets "no journey named
    'checkut'" and no way to see what the choices were.

    Read off the journey FILES rather than stored: the files are the declaration, and a name that
    was renamed on disk while a stored copy said otherwise would offer a journey nothing can run."""
    with TestClient(app) as client:
        pid = _project(client, str(tmp_path))
        assert client.get(f"/api/projects/{pid}/journeys").json()["names"] == []

        _journey_file(str(tmp_path))
        assert client.get(f"/api/projects/{pid}/journeys").json()["names"] == ["render"]
