"""A GitHub that speaks the App endpoints, for tests: an httpx MockTransport that holds the app's RSA
key pair and VERIFIES every JWT it is handed with the public key — so a test that passes proves the
JWT Glyph signs is one GitHub would accept, not just that a header was set."""
from __future__ import annotations

import base64
import json
import re
from urllib.parse import unquote
from datetime import datetime, timezone

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class FakeGitHubApp:
    def __init__(self, clock=lambda: 1_000_000.0):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                     serialization.NoEncryption()).decode()
        self.public = key.public_key()
        self.clock = clock
        self.app_id, self.client_id, self.slug = 42, "Iv1.fakeclient", "glyph-o"
        self.installations: dict[str, dict] = {}      # owner.lower() -> {"id", "repos": ["o/a"]}
        self.mint_status = 201
        self.token_lifetime = 3600
        self.network_down = False
        self.pat_good, self.pat_login, self.pat_id = "", "glyphy-bot", 77
        self.users: dict[str, dict] = {}              # login.lower() -> {"login", "id", "type"}
        self.codes: dict[str, dict] = {}              # manifest code -> conversion answer
        self.calls: list[tuple[str, str]] = []
        self.minted: list[str] = []
        self._n = 0

    # ---- helpers for tests -------------------------------------------------------------------
    def record(self, owner="o", *, installation_id=7, owner_type="Organization") -> dict:
        return {"owner": owner, "owner_type": owner_type, "app_id": self.app_id, "client_id": self.client_id,
                "slug": self.slug, "pem": self.pem, "bot_login": f"{self.slug}[bot]", "bot_id": 900,
                "installation_id": installation_id, "origin": "http://localhost:8765"}

    def install(self, owner="o", repos=("o/a",), inst_id=7):
        self.installations[owner.lower()] = {"id": inst_id, "repos": list(repos), "owner": owner}

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def jwt_ok(self, request: httpx.Request) -> bool:
        auth = request.headers.get("authorization", "")
        if not auth.startswith("Bearer "):
            return False
        try:
            head, body, sig = auth[7:].split(".")
            self.public.verify(_b64d(sig), f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
        except Exception:                                       # noqa: BLE001 - any failure is a bad JWT
            return False
        claims = json.loads(_b64d(body))
        return json.loads(_b64d(head)).get("alg") == "RS256" and claims.get("iss") in (self.client_id, self.app_id)

    def _token_of(self, request) -> str:
        auth = request.headers.get("authorization", "")
        return auth.split(" ", 1)[1] if " " in auth else ""

    def _inst_by_id(self, inst_id: int):
        return next((i for i in self.installations.values() if i["id"] == inst_id), None)

    # ---- the transport -------------------------------------------------------------------------
    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.network_down:
            raise httpx.ConnectError("down", request=request)
        path, method = request.url.path, request.method
        self.calls.append((method, path))
        m = re.fullmatch(r"/app/installations/(\d+)/access_tokens", path)
        if m and method == "POST":
            if not self.jwt_ok(request):
                return httpx.Response(401, json={"message": "A JSON web token could not be decoded"})
            inst = self._inst_by_id(int(m.group(1)))
            if inst is None:
                return httpx.Response(404, json={"message": "Not Found"})
            if self.mint_status != 201:
                return httpx.Response(self.mint_status, json={"message": "Bad credentials"})
            self._n += 1
            tok = f"ghs_fake{self._n}_{inst['id']}"
            self.minted.append(tok)
            exp = datetime.fromtimestamp(self.clock() + self.token_lifetime, tz=timezone.utc)
            return httpx.Response(201, json={"token": tok, "expires_at": exp.strftime("%Y-%m-%dT%H:%M:%SZ")})
        if path == "/installation/repositories":
            tok = self._token_of(request)
            if tok not in self.minted:
                return httpx.Response(401, json={"message": "Bad credentials"})
            inst = self._inst_by_id(int(tok.rsplit("_", 1)[1]))
            repos = inst["repos"] if inst else []
            return httpx.Response(200, json={"total_count": len(repos),
                                             "repositories": [{"full_name": r} for r in repos]})
        m = re.fullmatch(r"/(orgs|users)/([^/]+)/installation", path)
        if m:
            if not self.jwt_ok(request):
                return httpx.Response(401, json={"message": "bad jwt"})
            inst = self.installations.get(m.group(2).lower())
            if inst is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json={"id": inst["id"], "account": {"login": inst["owner"]}})
        m = re.fullmatch(r"/app/installations/(\d+)", path)
        if m:
            if not self.jwt_ok(request):
                return httpx.Response(401, json={"message": "bad jwt"})
            inst = self._inst_by_id(int(m.group(1)))
            if inst is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json={"id": inst["id"], "account": {"login": inst["owner"]}})
        if path == "/app":
            if not self.jwt_ok(request):
                return httpx.Response(401, json={"message": "bad jwt"})
            return httpx.Response(200, json={"id": self.app_id, "slug": self.slug, "client_id": self.client_id})
        if path == "/user":
            if self.pat_good and self._token_of(request) == self.pat_good:
                return httpx.Response(200, json={"login": self.pat_login, "id": self.pat_id})
            return httpx.Response(401, json={"message": "Bad credentials"})
        m = re.fullmatch(r"/app-manifests/([^/]+)/conversions", path)
        if m and method == "POST":
            got = self.codes.pop(m.group(1), None)
            if got is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(201, json=got)
        m = re.fullmatch(r"/users/([^/]+)", path)
        if m:
            u = self.users.get(unquote(m.group(1)).lower())
            return httpx.Response(200, json=u) if u else httpx.Response(404, json={"message": "Not Found"})
        return httpx.Response(404, json={"message": f"fake has no {method} {path}"})
