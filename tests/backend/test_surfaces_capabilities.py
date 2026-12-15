"""A capability runs against a named surface, and falls back to the preview URL as it always did.

Adapted to the actual harness (no shared `client`/`project_id` fixtures — see
tests/backend/test_surfaces_api.py): a synchronous `TestClient(app)` context manager, with the
project created inline via `POST /api/projects`. `_surface_for` is async and module-level in
server.py, so it is called with `asyncio.run(...)` from inside the synchronous test body — the same
pattern `test_surfaces_api.py`'s `_stored_accounts` uses to reach the DB from a TestClient test.
`preview_url` is set via `PATCH /api/projects/{id}` (there is no `POST` route for an existing
project — only `POST /api/projects` for creation).

`_surface_for` returns `(surface, error)`, not just a surface: "nothing is configured at all" and
"that name isn't among what IS configured" are different problems sending the operator to different
places, so the two `None` cases carry distinct messages (fix round 2)."""
import asyncio

from fastapi.testclient import TestClient

from glyph import server
from glyph.knowledge.surfaces import Surface
from glyph.server import _surface_for, app


def _project(client):
    return client.post("/api/projects", json={"name": "P"}).json()["id"]


def test_named_surface_is_chosen():
    with TestClient(app) as client:
        pid = _project(client)
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [{"name": "app", "url": "http://a.test"},
                         {"name": "backoffice", "url": "http://b.test"}], "accounts": []})

        got, err = asyncio.run(_surface_for(pid, "backoffice"))
        assert got == Surface(name="backoffice", url="http://b.test")
        assert err == ""


def test_no_name_takes_the_first_surface():
    with TestClient(app) as client:
        pid = _project(client)
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [{"name": "app", "url": "http://a.test"},
                         {"name": "backoffice", "url": "http://b.test"}], "accounts": []})

        got, err = asyncio.run(_surface_for(pid, ""))
        assert got.name == "app"
        assert err == ""


def test_a_project_with_only_a_preview_url_still_works():
    with TestClient(app) as client:
        pid = _project(client)
        client.patch(f"/api/projects/{pid}", json={"preview_url": "http://legacy.test"})

        got, err = asyncio.run(_surface_for(pid, ""))
        assert got is not None and got.url == "http://legacy.test"
        assert err == ""


def test_an_unknown_surface_name_is_none_not_the_first_one():
    # silently running against the wrong surface is worse than refusing
    with TestClient(app) as client:
        pid = _project(client)
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [{"name": "app", "url": "http://a.test"}], "accounts": []})

        got, err = asyncio.run(_surface_for(pid, "backoffice"))
        assert got is None
        # named-but-missing gets a SPECIFIC message (what's actually configured), not the generic
        # "nothing configured" one — a typo must not read like an empty project
        assert "backoffice" in err and "app" in err


def test_nothing_configured_and_unknown_name_get_different_messages():
    # the two None cases send the operator to different places: "go configure something" vs.
    # "look at what you already configured, you named the wrong one"
    with TestClient(app) as client:
        pid_empty = _project(client)
        _, nothing_err = asyncio.run(_surface_for(pid_empty, ""))

        pid_configured = _project(client)
        client.put(f"/api/projects/{pid_configured}/surfaces", json={
            "surfaces": [{"name": "app", "url": "http://a.test"}], "accounts": []})
        _, typo_err = asyncio.run(_surface_for(pid_configured, "ghost"))

        assert nothing_err != typo_err
        assert "Dev env" in nothing_err
        assert "no surface named" in typo_err and "ghost" in typo_err


def test_audit_backward_compat_and_refuses_unknown_surface(monkeypatch):
    """`improve_audit` has no other functional test anywhere — this is its only regression guard.
    No real browser: `_audit_fetch_dom` is faked so this proves the SURFACE-RESOLUTION wiring this
    task changed, not the audit heuristics themselves (those are covered in test_improve_audit.py)."""
    calls = []

    async def fake_fetch_dom(url, accounts=None, account=""):
        calls.append((url, accounts, account))
        return {"title": "T", "meta": {"description": "d", "viewport": "v"}, "lang": "en",
                "og": {"og:title": "t"}, "h1_count": 1, "images_missing_alt": 0,
                "inputs_missing_label": 0, "buttons_missing_name": 0, "links": []}

    monkeypatch.setattr(server, "_audit_fetch_dom", fake_fetch_dom)

    with TestClient(app) as client:
        pid = _project(client)

        # nothing configured at all -> refuses before touching the browser
        res = asyncio.run(server.improve_audit(pid, surface_name=""))
        assert res["ok"] is False and "Dev env" in res["error"]
        assert calls == []

        # preview_url-only project -> BACKWARD COMPAT: still runs, against the legacy url, no account
        client.patch(f"/api/projects/{pid}", json={"preview_url": "http://legacy.test"})
        res = asyncio.run(server.improve_audit(pid, surface_name=""))
        assert res["ok"] is True
        assert calls[-1] == ("http://legacy.test", [], "")

        # a named surface that does not exist -> refuses with the SPECIFIC message and never
        # silently substitutes the "app" surface that IS configured
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [{"name": "app", "url": "http://a.test"}], "accounts": []})
        before = len(calls)
        res = asyncio.run(server.improve_audit(pid, surface_name="ghost"))
        assert res["ok"] is False
        assert "no surface named" in res["error"] and "ghost" in res["error"]
        assert len(calls) == before                # no browser call happened


def test_uxwalk_backward_compat_and_refuses_unknown_surface(monkeypatch):
    """`improve_uxwalk` has no other functional test anywhere — this is its only regression guard.
    Both `_audit_fetch_dom` (route discovery off the homepage) and `_capture_design` (per-route
    capture) are faked; neither needs a real browser or LLM to prove the surface-resolution wiring."""
    dom_calls, capture_calls = [], []

    async def fake_fetch_dom(url, accounts=None, account=""):
        dom_calls.append((url, accounts, account))
        return {"links": []}

    async def fake_capture(url, accounts=None, account=""):
        capture_calls.append((url, accounts, account))
        return []                                   # empty shots -> no LLM reviewer is ever touched

    monkeypatch.setattr(server, "_audit_fetch_dom", fake_fetch_dom)
    monkeypatch.setattr(server, "_capture_design", fake_capture)

    with TestClient(app) as client:
        pid = _project(client)

        res = asyncio.run(server.improve_uxwalk(pid, surface_name=""))
        assert res["ok"] is False and "Dev env" in res["error"]
        assert dom_calls == [] and capture_calls == []

        client.patch(f"/api/projects/{pid}", json={"preview_url": "http://legacy.test"})
        res = asyncio.run(server.improve_uxwalk(pid, surface_name=""))
        assert dom_calls[-1] == ("http://legacy.test", [], "")

        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [{"name": "app", "url": "http://a.test"}], "accounts": []})
        before = len(dom_calls)
        res = asyncio.run(server.improve_uxwalk(pid, surface_name="ghost"))
        assert res["ok"] is False
        assert "no surface named" in res["error"] and "ghost" in res["error"]
        assert len(dom_calls) == before             # no browser call happened


def test_a_user_test_refuses_a_surface_it_cannot_sign_in_to(tmp_path):
    # improve_usertest hands the browser to a SESSION, and the session's BrowserTool (built by
    # build_registry() in server.py) is never given the project's accounts — unlike improve_audit/
    # uxwalk/design_review, which drive the browser directly and genuinely can sign in. Telling the
    # session to call sign_in anyway would just burn turns on a call that always fails, so a surface
    # naming an account must be refused up front rather than handed a doomed instruction.
    with TestClient(app) as client:
        pid = _project(client)
        client.patch(f"/api/projects/{pid}", json={"root_dir": str(tmp_path)})  # past "set a project folder"
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [{"name": "backoffice", "url": "http://b.test", "account": "admin"}],
            "accounts": [{"name": "admin", "username": "a@x.test", "password": "s3cret",
                          "sign_in_url": "http://b.test/login"}]})

        res = client.post(f"/api/projects/{pid}/improve/usertest?surface_name=backoffice")
        body = res.json()

        assert body["ok"] is False
        assert "cannot sign in yet" in body["error"]
        assert "backoffice" in body["error"]
        assert "s3cret" not in res.text and "a@x.test" not in res.text   # no credential, ever


def test_a_user_test_still_runs_against_a_surface_with_no_account(tmp_path):
    # the fix must not regress the working case: a surface (or legacy preview_url) that names no
    # account still opens a session exactly as before.
    with TestClient(app) as client:
        pid = _project(client)
        client.patch(f"/api/projects/{pid}", json={"root_dir": str(tmp_path)})
        client.patch(f"/api/projects/{pid}", json={"preview_url": "http://legacy.test"})

        res = client.post(f"/api/projects/{pid}/improve/usertest")
        body = res.json()

        assert body["ok"] is True and body.get("session_id")


# --- the seam between the browser tool and the capabilities -------------------------------------
# Surface RESOLUTION was tested above; what a surface's ACCOUNT causes was not. Nothing asserted
# that the project's accounts and the surface's account name actually reach `_audit_fetch_dom` /
# `_capture_design`, so `parse()`, the closure capture of `surface.account` and the `accounts=`
# keyword could all have been deleted with the suite still green.

_ACCOUNT = {"name": "admin", "username": "a@x.test", "password": "s3cret",
            "sign_in_url": "http://b.test/login"}


def _signed_in_project(client):
    """A project whose only surface signs in as a real account."""
    pid = _project(client)
    client.put(f"/api/projects/{pid}/surfaces", json={
        "surfaces": [{"name": "backoffice", "url": "http://b.test", "account": "admin"}],
        "accounts": [_ACCOUNT]})
    return pid


def _clean_dom(links=()):
    return {"title": "T", "meta": {"description": "d", "viewport": "v"}, "lang": "en",
            "og": {"og:title": "t"}, "h1_count": 1, "images_missing_alt": 0,
            "inputs_missing_label": 0, "buttons_missing_name": 0, "links": list(links)}


def _assert_signed_in_as_admin(call):
    """The recorded (url, accounts, account) of a capability's browser call."""
    url, accounts, account = call
    assert url == "http://b.test"
    assert account == "admin"                         # the SURFACE's account name reached the call
    # …and the project's accounts came with it, carrying the credential the tool needs to fill in.
    # Without this the tool would answer "no account named 'admin' (known: none configured)".
    assert [a.name for a in accounts] == ["admin"]
    assert accounts[0].password == "s3cret"


def test_the_audit_signs_in_as_the_surfaces_account(monkeypatch):
    calls = []

    async def fake_fetch_dom(url, accounts=None, account=""):
        calls.append((url, accounts, account))
        return _clean_dom()

    monkeypatch.setattr(server, "_audit_fetch_dom", fake_fetch_dom)

    with TestClient(app) as client:
        pid = _signed_in_project(client)
        res = asyncio.run(server.improve_audit(pid, surface_name="backoffice"))

        assert res["ok"] is True
        _assert_signed_in_as_admin(calls[-1])


def test_the_uxwalk_signs_in_as_the_surfaces_account(monkeypatch):
    dom_calls, capture_calls = [], []

    async def fake_fetch_dom(url, accounts=None, account=""):
        dom_calls.append((url, accounts, account))
        return {"links": ["/reports"]}

    async def fake_capture(url, accounts=None, account=""):
        capture_calls.append((url, accounts, account))
        return []                                   # empty shots -> no LLM reviewer is ever touched

    monkeypatch.setattr(server, "_audit_fetch_dom", fake_fetch_dom)
    monkeypatch.setattr(server, "_capture_design", fake_capture)

    with TestClient(app) as client:
        pid = _signed_in_project(client)
        asyncio.run(server.improve_uxwalk(pid, surface_name="backoffice"))

        # BOTH legs sign in: each opens its own browser tool, so no cookie carries between them
        _assert_signed_in_as_admin(dom_calls[-1])
        assert capture_calls and capture_calls[-1][2] == "admin"
        assert [a.name for a in capture_calls[-1][1]] == ["admin"]


def test_the_design_review_signs_in_as_the_surfaces_account(monkeypatch):
    calls = []

    async def fake_capture(url, accounts=None, account=""):
        calls.append((url, accounts, account))
        return []            # no shots -> the endpoint stops before any vision model is built

    monkeypatch.setattr(server, "_capture_design", fake_capture)

    with TestClient(app) as client:
        pid = _signed_in_project(client)
        body = server.ImproveDesignReview(area="frontend", categories=["ui"], surface_name="backoffice")
        asyncio.run(server.improve_design_review(pid, body))

        _assert_signed_in_as_admin(calls[-1])


# --- a refused sign-in refuses the run, and destroys nothing -------------------------------------

class _RefusingBrowser:
    """A BrowserTool whose `sign_in` refuses exactly the way the real one does for the commonest,
    most mundane trigger: an account configured without a `sign_in_url`. The refusal is a normal
    `{"ok": False, ...}` result, not an exception — which is precisely why swallowing the return
    value made it indistinguishable from success."""

    def __init__(self, headless=False, vision=False, accounts=None):
        self.accounts = list(accounts or [])
        self._page = None

    async def run(self, args):
        if getattr(args, "action", "") == "sign_in":
            return {"ok": False, "error": "account 'admin' has no sign_in_url — set one so the "
                                          "credential is only ever typed into a page this account "
                                          "declares."}
        return {"ok": True}

    async def close(self):
        pass


def _no_persisting(monkeypatch):
    """Trip-wire every ledger-REPLACING write a failed sign-in used to reach. Each of these throws
    the previous findings away to make room for what it was handed, so being called at all with a
    login page's contents is the damage."""
    from glyph.knowledge.improve import ProposalStore
    wrote = []
    for name in ("replace_health", "replace_area", "replace_audit_kind"):
        monkeypatch.setattr(ProposalStore, name,
                            lambda self, *a, _n=name, **k: (wrote.append(_n), [])[1])
    return wrote


def test_a_failed_sign_in_refuses_the_audit_and_wipes_nothing(monkeypatch):
    import glyph.tools.browser as browser_mod
    monkeypatch.setattr(browser_mod, "BrowserTool", _RefusingBrowser)
    wrote = _no_persisting(monkeypatch)

    with TestClient(app) as client:
        pid = _signed_in_project(client)
        res = asyncio.run(server.improve_audit(pid, surface_name="backoffice"))

        assert res["ok"] is False
        assert "could not sign in" in res["error"] and "backoffice" in res["error"]
        assert "no sign_in_url" in res["error"]        # the ACTUAL reason, not a generic failure
        assert wrote == []                             # the previous findings are still there
        assert "s3cret" not in res["error"] and "a@x.test" not in res["error"]


def test_a_failed_sign_in_refuses_the_design_review_and_wipes_nothing(monkeypatch):
    import glyph.tools.browser as browser_mod
    monkeypatch.setattr(browser_mod, "BrowserTool", _RefusingBrowser)
    wrote = _no_persisting(monkeypatch)

    with TestClient(app) as client:
        pid = _signed_in_project(client)
        body = server.ImproveDesignReview(area="frontend", categories=["ui"], surface_name="backoffice")
        res = asyncio.run(server.improve_design_review(pid, body))

        assert res["ok"] is False
        assert "could not sign in" in res["error"] and "backoffice" in res["error"]
        assert wrote == []
        assert "s3cret" not in res["error"] and "a@x.test" not in res["error"]


def test_a_failed_sign_in_refuses_the_uxwalk_and_wipes_nothing(monkeypatch):
    import glyph.tools.browser as browser_mod
    monkeypatch.setattr(browser_mod, "BrowserTool", _RefusingBrowser)
    wrote = _no_persisting(monkeypatch)

    with TestClient(app) as client:
        pid = _signed_in_project(client)
        res = asyncio.run(server.improve_uxwalk(pid, surface_name="backoffice"))

        assert res["ok"] is False
        assert "could not sign in" in res["error"] and "backoffice" in res["error"]
        assert wrote == []
        assert "s3cret" not in res["error"] and "a@x.test" not in res["error"]


# --- a signed-in surface's links cannot be probed signed-out -------------------------------------

def test_a_signed_in_surface_files_no_broken_link_findings(monkeypatch):
    """`check_link` is a bare httpx client with no cookie jar, so behind a login every internal link
    answers 401/403 and gets filed as broken — up to the cap of 40, with `replace_health` discarding
    the real findings to make room. The same page WITHOUT an account still gets its links checked."""
    checked = []

    async def fake_fetch_dom(url, accounts=None, account=""):
        return _clean_dom(links=["/reports", "/settings"])

    async def fake_check_link(u):
        checked.append(u)
        return 403

    monkeypatch.setattr(server, "_audit_fetch_dom", fake_fetch_dom)
    monkeypatch.setattr(server, "_audit_check_link", fake_check_link)

    with TestClient(app) as client:
        pid = _signed_in_project(client)
        res = asyncio.run(server.improve_audit(pid, surface_name="backoffice"))

        assert res["ok"] is True
        assert res["links_checked"] is False                  # and the result SAYS the links were skipped
        assert checked == []                                  # nothing was probed signed-out
        assert [p for p in res["proposals"] if "broken link" in p["title"].lower()] == []

        # the control: the identical page with no account still gets its links checked, so the skip
        # is the account's doing and not a broken link audit
        open_pid = _project(client)
        client.put(f"/api/projects/{open_pid}/surfaces", json={
            "surfaces": [{"name": "public", "url": "http://b.test"}], "accounts": []})
        res = asyncio.run(server.improve_audit(open_pid, surface_name="public"))

        assert res["links_checked"] is True
        assert checked                                        # the very same links WERE probed
        assert [p for p in res["proposals"] if "broken link" in p["title"].lower()]


# --- an unreachable surface must not read as a clean (empty) audit --------------------------------

def test_an_unreachable_audit_leaves_existing_health_findings_intact(monkeypatch):
    """When the site cannot be loaded, `_audit_fetch_dom` returns `{}` — indistinguishable, before
    this fix, from a clean audit that genuinely found nothing. That emptiness used to flow straight
    into `replace_health([])`, which drops every proposed static health finding: a mere outage
    silently erased real findings. An audit that could not load anything must say so honestly and
    must NOT touch the store."""
    from glyph.knowledge.improve import ProposalStore, Proposal

    async def fake_fetch_dom(url, accounts=None, account=""):
        return {}                                          # unreachable: never {} for a real page

    monkeypatch.setattr(server, "_audit_fetch_dom", fake_fetch_dom)

    with TestClient(app) as client:
        pid = _project(client)
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [{"name": "app", "url": "http://a.test"}], "accounts": []})

        existing = Proposal(id="seo1", category="health", area="/", title="Add a page <title>",
                            rationale="r", planned_change="c", tier="subjective",
                            source={"audit_kind": "seo", "severity": "high"}, est_risk="low",
                            status="proposed", found_by="audit")
        ProposalStore(server.project_dir(pid)).save([existing])

        res = asyncio.run(server.improve_audit(pid, surface_name="app"))

        assert res["ok"] is False
        assert "a.test" in res["error"] or "preview" in res["error"].lower()
        stored = ProposalStore(server.project_dir(pid)).load()
        assert [p.id for p in stored] == ["seo1"]              # the existing finding is untouched


# --- before/after initiative screenshots resolve a surface too ------------------------------------

def test_a_surfaces_only_project_still_gets_initiative_screenshots(monkeypatch, tmp_path):
    """`_capture_initiative_shots` used to read `preview_url` directly and bail out with `[]` when it
    was empty — exactly the shape a surfaces-configured, no-`preview_url` project has. That silently
    dropped before/after screenshots for every built initiative on such a project. Routed through
    `_surface_for` it must pick up the configured surface's url instead."""
    import glyph.improve.smoke as smoke_mod
    from glyph.knowledge.improve import ProposalStore, Proposal

    async def fake_smoke(url):
        assert url == "http://a.test"                     # the SURFACE's url, not an empty preview_url
        return {"passed": True, "output": "ok"}

    capture_calls = []

    async def fake_capture(url, accounts=None, account=""):
        capture_calls.append((url, accounts, account))
        return [{"label": "desktop", "data_url": "data:image/png;base64,AAAA"}]

    async def fake_run_command(cmd, root):
        if cmd[:2] == ["git", "checkout"]:
            return ""
        if cmd[:3] == ["git", "rev-parse", "--abbrev-ref"]:
            return "initiative/feat"
        return ""

    monkeypatch.setattr(smoke_mod, "http_boot_smoke", fake_smoke)
    monkeypatch.setattr(server, "_capture_design", fake_capture)
    monkeypatch.setattr(server, "_run_command", fake_run_command)
    import glyph.persistence.initiative_shots as shots_mod
    monkeypatch.setattr(shots_mod, "save_shot", lambda *a, **k: True)

    with TestClient(app) as client:
        pid = _project(client)
        client.put(f"/api/projects/{pid}/surfaces", json={
            "surfaces": [{"name": "app", "url": "http://a.test"}], "accounts": []})

        proposal = Proposal(id="init1", category="initiative", area="/", title="A feature",
                            rationale="r", planned_change="c", tier="subjective",
                            source={"initiative_branch": "initiative/feat", "orig_branch": "main"},
                            est_risk="low", status="review", found_by="steward")
        ProposalStore(server.project_dir(pid)).save([proposal])

        labels = asyncio.run(server._capture_initiative_shots(
            pid, str(tmp_path), "initiative/feat", "main"))

        assert labels                                          # screenshots were actually captured
        assert capture_calls and all(c[0] == "http://a.test" for c in capture_calls)


# --- the autonomous loop resolves a surface too ---------------------------------------------------

def test_autopilot_surface_prefers_a_configured_surface_and_still_falls_back():
    """The seam all four autonomous refills go through. The UI tells the operator surfaces SUPERSEDE
    the Preview URL field, so a project that configured surfaces and left `preview_url` empty must
    not silently lose the autonomous half of these capabilities."""
    with TestClient(app) as client:
        pid = _signed_in_project(client)                       # surfaces set, preview_url never set
        surface, accounts = asyncio.run(server._autopilot_surface(pid))
        assert surface.url == "http://b.test" and surface.account == "admin"
        assert [a.name for a in accounts] == ["admin"]

        legacy = _project(client)
        client.patch(f"/api/projects/{legacy}", json={"preview_url": "http://legacy.test"})
        surface, accounts = asyncio.run(server._autopilot_surface(legacy))
        assert surface.url == "http://legacy.test" and surface.account == ""
        assert accounts == []

        surface, accounts = asyncio.run(server._autopilot_surface(_project(client)))
        assert surface is None                                 # neither -> the caller's "skip" case


def test_the_autonomous_audit_finds_a_surface_when_preview_url_is_empty(monkeypatch):
    calls = []

    async def fake_fetch_dom(url, accounts=None, account=""):
        calls.append((url, accounts, account))
        return _clean_dom()

    monkeypatch.setattr(server, "_audit_fetch_dom", fake_fetch_dom)

    with TestClient(app) as client:
        pid = _signed_in_project(client)
        asyncio.run(server._autopilot_audit_refill(pid))

        _assert_signed_in_as_admin(calls[-1])


def test_the_autonomous_uxwalk_finds_a_surface_when_preview_url_is_empty(monkeypatch):
    calls = []

    async def fake_fetch_dom(url, accounts=None, account=""):
        calls.append((url, accounts, account))
        return {"links": []}

    monkeypatch.setattr(server, "_audit_fetch_dom", fake_fetch_dom)

    with TestClient(app) as client:
        pid = _signed_in_project(client)
        asyncio.run(server._autopilot_uxwalk_refill(pid))

        _assert_signed_in_as_admin(calls[-1])


def test_the_autonomous_initiative_scan_finds_a_surface_when_preview_url_is_empty(monkeypatch, tmp_path):
    shots, texts = [], []

    async def fake_capture(url, accounts=None, account=""):
        shots.append((url, accounts, account))
        return []

    async def fake_text(url, accounts=None, account=""):
        texts.append((url, accounts, account))
        return ""

    async def fake_finder(goal, shots_in, page_text):
        return []

    monkeypatch.setattr(server, "_capture_design", fake_capture)
    monkeypatch.setattr(server, "_capture_page_text", fake_text)
    monkeypatch.setattr("glyph.improve.initiatives.make_initiative_finder", lambda llm: fake_finder)

    with TestClient(app) as client:
        pid = _signed_in_project(client)
        client.patch(f"/api/projects/{pid}", json={"goal": "be the best back office"})
        asyncio.run(server._autopilot_initiative_refill(pid, str(tmp_path)))

        _assert_signed_in_as_admin(shots[-1])
        _assert_signed_in_as_admin(texts[-1])


# --- a surface's declared `part` beats `_preview_part_name`'s own inference -----------------------

def test_preview_part_name_prefers_a_declared_part_over_inference(monkeypatch):
    """The settings UI lets an operator say which repository serves a surface (`Surface.part`), and
    nothing consumed it — `_preview_part_name` always ran its own inference (single-UI-folder guess,
    or a refusal to "" when several parts could be it) even when the human had already said which one
    it is. An explicit statement must beat a guess: when `declared` is given, `_preview_part_name`
    must use it directly and never even run the ambiguous-parts inference that would have refused."""
    async def fake_parts(project_id):
        raise AssertionError("a declared part must short-circuit before part inference ever runs")

    monkeypatch.setattr(server, "_project_repo_parts", fake_parts)

    name = asyncio.run(server._preview_part_name("proj", declared="backoffice"))

    assert name == "backoffice"


# --- the two audits narrate the link-check skip in the same order ---------------------------------

def test_the_autonomous_audit_narrates_the_skipped_link_check_after_the_header(monkeypatch):
    """`improve_audit` logs the "🔎 Auditing…" header, THEN (when signed in) the "skipping the link
    check" note. `_autopilot_audit_refill` used to log them in the opposite order — same run, same
    two lines, inconsistent order for no reason. They must match."""
    async def fake_fetch_dom(url, accounts=None, account=""):
        return _clean_dom()

    monkeypatch.setattr(server, "_audit_fetch_dom", fake_fetch_dom)

    with TestClient(app) as client:
        pid = _signed_in_project(client)
        server._autopilot_logs.pop(pid, None)
        asyncio.run(server._autopilot_audit_refill(pid))

        texts = [l["text"] for l in server._autopilot_logs.get(pid, [])]
        header_i = next(i for i, t in enumerate(texts) if "Auditing the running site" in t)
        skip_i = next(i for i, t in enumerate(texts) if "skipping the link check" in t)
        assert header_i < skip_i               # header first, THEN the caveat — matches improve_audit
