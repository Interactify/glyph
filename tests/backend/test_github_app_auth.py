"""GithubAuth: an installation token per repository from the app that covers it, the PAT otherwise,
and a live state per connection that never calls a dead credential connected."""
from __future__ import annotations

import base64
import json

import httpx

from glyph.github.app_auth import GithubAuth, make_jwt
from tests.backend.github_app_fakes import FakeGitHubApp


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def _auth(fake, apps, *, pat="", clock=None, saved=None):
    async def save(rec):
        if saved is not None:
            saved.append(rec)
        apps[rec["owner"].lower()] = rec
    return GithubAuth(lambda: apps, lambda: pat, pat_identity_getter=lambda: ("glyphy-bot", 77) if pat else None,
                      transport=fake.transport, clock=clock or fake.clock, save_app=save)


def _b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def test_jwt_is_rs256_and_short_lived():
    fake = FakeGitHubApp()
    tok = make_jwt(fake.record(), now=1000)
    head, body, _sig = tok.split(".")
    assert json.loads(_b64d(head))["alg"] == "RS256"
    claims = json.loads(_b64d(body))
    assert claims == {"iat": 940, "exp": 1540, "iss": fake.client_id}
    req = httpx.Request("GET", "https://api.github.com/app", headers={"Authorization": f"Bearer {tok}"})
    assert fake.jwt_ok(req)


async def test_token_for_mints_once_and_reuses_until_five_minutes_left():
    clock = Clock()
    fake = FakeGitHubApp(clock=clock)
    fake.install("o", ["o/a"])
    auth = _auth(fake, {"o": fake.record("o")}, clock=clock)
    first = await auth.token_for("https://github.com/o/a")
    assert first.startswith("ghs_") and await auth.token_for("o__a") == first
    assert len(fake.minted) == 1
    clock.t += 3600 - 299
    assert await auth.token_for("o__a") != first
    assert len(fake.minted) == 2


async def test_owner_match_is_case_insensitive():
    fake = FakeGitHubApp()
    fake.install("ExampleOrg", ["ExampleOrg/x"])
    auth = _auth(fake, {"exampleorg": fake.record("ExampleOrg")})
    assert (await auth.token_for("https://github.com/exampleorg/x")).startswith("ghs_")
    assert (await auth.token_for("git@github.com:EXAMPLEORG/x.git")).startswith("ghs_")


async def test_repo_outside_installation_falls_back_to_pat():
    fake = FakeGitHubApp()
    fake.install("o", ["o/a"])
    with_pat = _auth(fake, {"o": fake.record("o")}, pat="ghp_pat")
    assert await with_pat.token_for("o__b") == "ghp_pat"
    assert await with_pat.via("o__b") == "token"
    assert await with_pat.via("o__a") == "app"
    without = _auth(fake, {"o": fake.record("o")})
    assert await without.token_for("o__b") == ""
    assert await without.via("o__b") == "none"


async def test_rejected_key_falls_back_and_status_says_rejected():
    fake = FakeGitHubApp()
    fake.install("o", ["o/a"])
    fake.mint_status = 401
    auth = _auth(fake, {"o": fake.record("o")}, pat="ghp_pat")
    assert await auth.token_for("o__a") == "ghp_pat"
    app = next(c for c in await auth.status() if c["kind"] == "app")
    assert app["state"] == "rejected" and app["owner"] == "o"


async def test_installation_found_by_owner_without_callback():
    fake = FakeGitHubApp()
    fake.install("o", ["o/a"], inst_id=31)
    saved: list = []
    apps = {"o": fake.record("o", installation_id=None)}
    auth = _auth(fake, apps, saved=saved)
    assert (await auth.token_for("o__a")).startswith("ghs_")
    assert ("GET", "/orgs/o/installation") in fake.calls
    assert saved and saved[-1]["installation_id"] == 31


async def test_uninstalled_app_is_not_installed():
    fake = FakeGitHubApp()
    auth = _auth(fake, {"o": fake.record("o", installation_id=None)})
    app = (await auth.status())[0]
    assert app["state"] == "not_installed"
    assert app["install_url"] == f"https://github.com/apps/{fake.slug}/installations/new"
    assert app["manage_url"] == f"https://github.com/organizations/o/settings/apps/{fake.slug}"


async def test_network_failure_is_unreachable():
    fake = FakeGitHubApp()
    fake.install("o", ["o/a"])
    fake.network_down = True
    auth = _auth(fake, {"o": fake.record("o")}, pat="ghp_pat")
    assert await auth.token_for("o__a") == "ghp_pat"
    states = {c["kind"]: c["state"] for c in await auth.status()}
    assert states == {"app": "unreachable", "token": "unreachable"}


async def test_pat_state():
    fake = FakeGitHubApp()
    fake.pat_good = "ghp_good"
    ok = await _auth(fake, {}, pat="ghp_good").status()
    assert ok == [{"kind": "token", "owner": "", "state": "ok", "bot_login": "glyphy-bot"}]
    bad = await _auth(fake, {}, pat="ghp_dead").status()
    assert bad[0]["state"] == "rejected"
    assert await _auth(fake, {}).status() == []


async def test_status_is_cached_for_sixty_seconds():
    clock = Clock()
    fake = FakeGitHubApp(clock=clock)
    fake.install("o", ["o/a", "o/b"])
    auth = _auth(fake, {"o": fake.record("o")}, clock=clock)
    first = await auth.status()
    assert first[0]["state"] == "ok" and first[0]["repos"] == 2 and first[0]["bot_login"] == "glyph-o[bot]"
    n = len(fake.calls)
    clock.t += 59
    assert await auth.status() == first and len(fake.calls) == n
    clock.t += 2
    await auth.status()
    assert len(fake.calls) > n


async def test_secrets_never_in_status():
    fake = FakeGitHubApp()
    fake.install("o", ["o/a"])
    fake.pat_good = "ghp_good"
    auth = _auth(fake, {"o": fake.record("o")}, pat="ghp_good")
    await auth.token_for("o__a")
    text = json.dumps(await auth.status())
    assert fake.pem.splitlines()[1] not in text and "ghp_good" not in text
    assert not any(t in text for t in fake.minted)


async def test_identity_for_names_the_covering_app():
    fake = FakeGitHubApp()
    fake.install("o", ["o/a"])
    auth = _auth(fake, {"o": fake.record("o")}, pat="ghp_pat")
    await auth.token_for("o__a")
    assert auth.identity_for("o__a") == ("glyph-o[bot]", 900)
    assert auth.identity_for("o__b") == ("glyphy-bot", 77)


async def test_forget_drops_the_cached_token():
    fake = FakeGitHubApp()
    fake.install("o", ["o/a"])
    auth = _auth(fake, {"o": fake.record("o")})
    await auth.token_for("o__a")
    auth.forget("O")
    await auth.token_for("o__a")
    assert len(fake.minted) == 2


async def test_status_drops_a_token_refused_since_cached():
    clock = Clock()
    fake = FakeGitHubApp(clock=clock)
    fake.install("o", ["o/a"])
    auth = _auth(fake, {"o": fake.record("o")}, clock=clock)
    await auth.token_for("o__a")
    fake.minted.clear()                      # GitHub forgot the token (revoked) — the cache did not
    clock.t += 61
    app = (await auth.status())[0]
    assert app["state"] == "ok" and len(fake.minted) == 1
    fake.minted.clear()
    fake.mint_status = 401                   # ...and now the key is refused too
    clock.t += 61
    assert (await auth.status())[0]["state"] == "rejected"


async def test_check_mints_now_and_names_the_state():
    fake = FakeGitHubApp()
    fake.install("o", ["o/a"], inst_id=12)
    apps = {"o": fake.record("o", installation_id=None)}
    auth = _auth(fake, apps)
    assert await auth.check("O") == "ok" and apps["o"]["installation_id"] == 12
    assert await auth.check("nobody") == "none"
    fake.mint_status = 403
    auth.forget("o")
    assert await auth.check("o") == "rejected"


async def test_stale_installation_id_is_looked_up_again():
    """Uninstalled and installed again without the setup callback: the stored id is gone on GitHub."""
    fake = FakeGitHubApp()
    fake.install("o", ["o/a"], inst_id=99)
    saved: list = []
    apps = {"o": fake.record("o", installation_id=7)}
    auth = _auth(fake, apps, saved=saved)
    assert (await auth.token_for("o__a")).startswith("ghs_")
    assert saved[-1]["installation_id"] == 99


async def test_a_failing_app_is_not_retried_on_every_call():
    clock = Clock()
    fake = FakeGitHubApp(clock=clock)
    fake.install("o", ["o/a"])
    fake.mint_status = 401
    auth = _auth(fake, {"o": fake.record("o")}, pat="ghp_pat", clock=clock)
    for _ in range(5):
        assert await auth.token_for("o__a") == "ghp_pat"
    mints = lambda: sum(1 for c in fake.calls if c[1].endswith("/access_tokens"))  # noqa: E731
    assert mints() == 1
    clock.t += 61
    await auth.token_for("o__a")
    assert mints() == 2
    auth.forget("o")
    await auth.token_for("o__a")
    assert mints() == 3


async def test_a_repo_added_to_the_installation_is_seen():
    clock = Clock()
    fake = FakeGitHubApp(clock=clock)
    fake.install("o", ["o/a"])
    auth = _auth(fake, {"o": fake.record("o")}, clock=clock)
    await auth.token_for("o__a")
    fake.installations["o"]["repos"].append("o/b")
    assert (await auth.token_for("o__b")).startswith("ghs_")
    reads = lambda: sum(1 for c in fake.calls if c[1] == "/installation/repositories")  # noqa: E731
    n = reads()
    await auth.token_for("o__c")              # within the minute of o/b's re-read: not read again
    assert reads() == n
    clock.t += 61
    await auth.token_for("o__c")
    await auth.token_for("o__c")
    assert reads() == n + 1                  # a repo that is really not covered is re-read once a minute
