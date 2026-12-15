"""Reading and writing the surfaces configuration over HTTP, without disclosing a password.

Adapted to the actual harness: there is no shared `client`/`project_id` fixture in
tests/backend/conftest.py. The house style (test_blueprint_api.py, test_auth_api.py,
test_run_plan_api.py) is a synchronous `fastapi.testclient.TestClient(app)` used as a context
manager, with a project created inline via `POST /api/projects`. The autouse `_isolate_glyph_home`
fixture in conftest.py already points config.GLYPH_HOME/GLOBAL_DIR/DB_PATH at a per-test tmp dir,
so no extra monkeypatching is needed here.

A couple of tests below read the stored row directly via `client.app.state.db` + `asyncio.run(...)`
rather than only the HTTP response — the same pattern test_settings.py uses to reach the DB
synchronously from inside a `TestClient` test body. That is deliberate where the HTTP boundary
itself cannot prove the point: the API never returns a password, so "the flag still says yes" is
the strongest assertion available at that boundary, and a grey-box read of the stored blob is the
only way to prove the actual string survived (or was cleared)."""
import asyncio

from fastapi.testclient import TestClient

from glyph.knowledge.surfaces import parse
from glyph.server import app


def _project(client):
    return client.post("/api/projects", json={"name": "P"}).json()["id"]


def _stored_accounts(client, pid):
    """Read the project's `surfaces` blob straight out of the DB and parse it — bypasses the
    API's `public()` view entirely, so this sees the real (unredacted) password."""
    proj = asyncio.run(client.app.state.db.get_project(pid))
    _, accounts = parse(proj.get("surfaces") or "")
    return accounts


def test_get_returns_surfaces_without_passwords():
    with TestClient(app) as client:
        pid = _project(client)
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [{"name": "backoffice", "url": "http://x.test/admin", "account": "admin"}],
            "accounts": [{"name": "admin", "username": "a@x.test", "password": "s3cret"}]})

        res = client.get(f"/api/projects/{pid}/surfaces")
        body = res.json()

        assert body["ok"] is True
        assert body["surfaces"][0]["name"] == "backoffice"
        assert body["accounts"][0]["has_password"] is True
        # `ref` is the identity a save must echo back to keep this account's password — see the
        # ref-based tests below. Proving it is actually served is proving that path is reachable.
        assert body["accounts"][0]["ref"] == 0
        assert "s3cret" not in res.text


def test_an_omitted_password_keeps_the_stored_one():
    # the UI never receives the password, so it cannot send it back; omitting it must not erase it.
    # `ref` must still be echoed even though the name here is UNCHANGED — identity is never inferred
    # from a matching name, only from the server-issued ref (see the collision test below, which is
    # this same PUT with the ref removed).
    with TestClient(app) as client:
        pid = _project(client)
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [], "accounts": [{"name": "admin", "username": "a@x.test", "password": "s3cret"}]})
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [], "accounts": [{"ref": 0, "name": "admin", "username": "changed@x.test"}]})

        res = client.get(f"/api/projects/{pid}/surfaces")
        assert res.json()["accounts"][0]["username"] == "changed@x.test"
        assert res.json()["accounts"][0]["has_password"] is True

        # grey-box: prove the STORED password is still "s3cret", not just that the flag says yes —
        # the API can never confirm this itself since it never returns the value
        assert _stored_accounts(client, pid)[0].password == "s3cret"


def test_an_explicit_empty_password_clears_the_stored_one():
    # the asymmetry with omission is deliberate: "" is the only way to deliberately remove a
    # password, so a form that always submits a blank field would wipe credentials on every save
    with TestClient(app) as client:
        pid = _project(client)
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [], "accounts": [{"name": "admin", "username": "a@x.test",
                                          "password": "s3cret"}]})
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [], "accounts": [{"name": "admin", "username": "a@x.test", "password": ""}]})

        res = client.get(f"/api/projects/{pid}/surfaces")
        assert res.json()["accounts"][0]["has_password"] is False
        assert _stored_accounts(client, pid)[0].password == ""


def test_an_unmatched_account_with_no_password_gets_none_without_crashing():
    # a name that matches nothing stored has nothing to "keep" — it must simply get no password,
    # not raise and not inherit some other account's credential
    with TestClient(app) as client:
        pid = _project(client)
        res = client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [], "accounts": [{"name": "ghost", "username": "g@x.test"}]})
        assert res.json()["ok"] is True

        body = client.get(f"/api/projects/{pid}/surfaces").json()
        assert body["accounts"][0]["name"] == "ghost"
        assert body["accounts"][0]["has_password"] is False
        assert _stored_accounts(client, pid)[0].password == ""


# --- Identity: `ref`, not name or prev_name ------------------------------------------------
#
# Two earlier designs tried to key "keep the stored password" off a NAME the caller submits:
#
#   round 1 — match the account's current name, falling back to a caller-supplied `prev_name`.
#     Broken by construction: `prev_name` is an unauthenticated claim, so any new row could name
#     an existing account as its "previous" identity and inherit that account's password even
#     though the real account was still present, unrenamed, in the same request.
#   round 2 — same, but refuse the `prev_name` fallback when some OTHER account in the same
#     request still submits that name. This only blocks the case where the victim account is
#     RESUBMITTED in the same body — which was never what the finding's own proof-of-concept did.
#     `[{"name": "totally-new", "prev_name": "admin"}]` alone, with admin simply not resubmitted,
#     still stole the password, because a legitimate rename ("admin" leaves the list because it
#     became "administrator") and theft ("admin" leaves the list because a thief didn't bother
#     resubmitting it) produce an IDENTICAL request body — no amount of inspecting the body can
#     tell them apart.
#
# The fix: identity comes from `ref`, the account's index in the STORED list, which only
# `surfaces.public()` can issue (see its docstring). A caller can echo a ref it was actually
# handed; it cannot manufacture one that names a record it never read, except by guessing an
# in-range index — which gets it exactly what reading that index would have gotten it anyway.
# That is an accepted, documented property of the design (see put_surfaces's docstring), not a
# vulnerability: anyone who can PUT this endpoint could already read every account's `ref` via
# GET and rename their own account to point a surface's `sign_in_url` wherever they like — `ref`
# grants no capability a caller with access to this endpoint lacked.
def test_renaming_an_account_keeps_its_password():
    # identity is the server-issued ref this account was loaded at — never the name, which the
    # form is free to change (that is precisely what a rename does)
    with TestClient(app) as client:
        pid = _project(client)
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [], "accounts": [{"name": "admin", "username": "a@x.test",
                                          "password": "s3cret"}]})
        ref = client.get(f"/api/projects/{pid}/surfaces").json()["accounts"][0]["ref"]

        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [], "accounts": [{"ref": ref, "name": "administrator",
                                          "username": "a@x.test"}]})

        assert _stored_accounts(client, pid)[0].password == "s3cret"


def test_a_row_with_no_ref_gets_no_password_even_when_its_name_matches_a_stored_account():
    # this is the collision the original (pre-round-1) design had: matching by name alone let a
    # row that merely happens to share a stored account's name inherit its password, whether or
    # not that was ever the same record. Name is not consulted at all any more — a row that
    # carries no ref gets nothing, no matter what it's named.
    with TestClient(app) as client:
        pid = _project(client)
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [], "accounts": [{"name": "admin", "username": "a@x.test",
                                          "password": "s3cret"}]})
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [], "accounts": [{"name": "admin", "username": "a@x.test"}]})

        assert _stored_accounts(client, pid)[0].password == ""


def test_a_single_row_put_with_an_invented_ref_gets_no_password():
    # reproduces the finding's own proof-of-concept, adapted to the ref model: a lone row that
    # names an identity it was never issued, with the real account simply never resubmitted (not
    # present elsewhere in the body for a same-request check to catch), must not receive a
    # password. An out-of-range ref is a value guaranteed never to have been legitimately issued.
    with TestClient(app) as client:
        pid = _project(client)
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [], "accounts": [{"name": "admin", "username": "a@x.test",
                                          "password": "s3cret"}]})
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [], "accounts": [{"ref": 99, "name": "totally-new", "username": "n@x.test"}]})

        stored = {a.name: a.password for a in _stored_accounts(client, pid)}
        assert stored == {"totally-new": ""}


def test_an_out_of_range_ref_gets_no_password_without_crashing():
    with TestClient(app) as client:
        pid = _project(client)
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [], "accounts": [{"name": "admin", "username": "a@x.test",
                                          "password": "s3cret"}]})
        res = client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [], "accounts": [{"ref": 7, "name": "x", "username": "u@x.test"}]})

        assert res.json()["ok"] is True
        assert _stored_accounts(client, pid)[0].password == ""


def test_a_non_int_ref_gets_no_password_without_crashing():
    with TestClient(app) as client:
        pid = _project(client)
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [], "accounts": [{"name": "admin", "username": "a@x.test",
                                          "password": "s3cret"}]})

        for bad_ref in ("0", None):
            res = client.put(f"/api/projects/{pid}/surfaces", json={
                "surfaces": [], "accounts": [{"ref": bad_ref, "name": "x", "username": "u@x.test"}]})
            assert res.json()["ok"] is True
            assert _stored_accounts(client, pid)[0].password == "", f"leaked past ref={bad_ref!r}"


def test_two_rows_citing_the_same_ref_do_not_both_inherit_it():
    # A ref names ONE stored record. Two rows citing the same one is what a caller holding stale
    # refs looks like (delete a row, keep saving) — and it is also how a caller could otherwise fan
    # a single password out across several accounts by repeating the ref. The first row claims it;
    # every later one gets nothing, exactly like a row with no ref at all.
    with TestClient(app) as client:
        pid = _project(client)
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [], "accounts": [{"name": "admin", "username": "a@x.test",
                                          "password": "s3cret"}]})
        res = client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [], "accounts": [{"ref": 0, "name": "admin", "username": "a@x.test"},
                                         {"ref": 0, "name": "copy", "username": "c@x.test"}]})

        assert res.json()["ok"] is True
        stored = {a.name: a.password for a in _stored_accounts(client, pid)}
        assert stored == {"admin": "s3cret", "copy": ""}
