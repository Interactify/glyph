"""The URLs a project's product actually presents, and the accounts needed to reach them.

A project had exactly one `preview_url`, which describes a product with one public page. A solution
with a user-facing app, an internal back office and a marketing site cannot be described by it, and
nothing behind a login could be reached at all.

Pure over its input: the whole configuration is one JSON blob on the project row, and every function
here degrades rather than raises — an unparseable blob falls back to the `preview_url` a project has
had all along, so a bad edit costs a capability instead of breaking the project.

This module is also the only place that holds a credential value, which is why `redact` lives here:
whatever leaves the tool or an API goes through it first."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass

REDACTED = "[redacted]"


@dataclass
class Surface:
    """One addressable face of the product."""
    name: str
    url: str
    part: str = ""          # the repository serving it; "" when unknown
    account: str = ""       # the account to sign in with, by name


@dataclass
class Account:
    """A sign-in for a development environment. `password` never leaves this process."""
    name: str
    username: str
    password: str
    sign_in_url: str = ""


def parse(raw: str) -> tuple[list[Surface], list[Account]]:
    """Read the stored blob. Anything malformed yields empty lists — never an exception."""
    try:
        data = json.loads(raw or "") or {}
    except (json.JSONDecodeError, TypeError, ValueError):
        return [], []
    if not isinstance(data, dict):
        return [], []
    surfaces = [
        Surface(name=str(s.get("name") or "").strip(), url=str(s.get("url") or "").strip(),
                part=str(s.get("part") or "").strip(), account=str(s.get("account") or "").strip())
        for s in (data.get("surfaces") or []) if isinstance(s, dict)
    ]
    accounts = [
        Account(name=str(a.get("name") or "").strip(),
                username=str(a.get("username") or ""), password=str(a.get("password") or ""),
                sign_in_url=str(a.get("sign_in_url") or "").strip())
        for a in (data.get("accounts") or []) if isinstance(a, dict)
    ]
    # A half-built entry is dropped rather than kept: a surface with no URL cannot be visited, and an
    # account with no name cannot be asked for.
    return ([s for s in surfaces if s.name and s.url],
            [a for a in accounts if a.name])


def dump(surfaces: list[Surface], accounts: list[Account]) -> str:
    return json.dumps({"surfaces": [asdict(s) for s in surfaces],
                       "accounts": [asdict(a) for a in accounts]})


def resolve(raw: str, preview_url: str) -> list[Surface]:
    """The surfaces to work with. A project that never configured any keeps the single `preview_url`
    it has always had, named "app" — that fallback is what lets every existing caller keep working."""
    surfaces, _ = parse(raw)
    if surfaces:
        return surfaces
    url = (preview_url or "").strip()
    return [Surface(name="app", url=url)] if url else []


def account_for(raw: str, name: str) -> Account | None:
    _, accounts = parse(raw)
    return next((a for a in accounts if a.name == name), None)


def redact(text: str, accounts: list[Account]) -> str:
    """Replace every configured password in `text`. An empty password is skipped — otherwise a
    half-filled account in the UI would turn every character of every message into [redacted]."""
    out = text or ""
    for a in sorted((accounts or []), key=lambda a: len(a.password or ""), reverse=True):
        if a.password:
            out = out.replace(a.password, REDACTED)
    return out


def redact_obj(obj, accounts: list[Account]):
    """Redact every configured password from every string inside a result structure.

    Walking the object beats scrubbing its JSON: `json.dumps` escapes quotes, backslashes and
    control characters, so a password containing one appears in the dumped text in a form the raw
    replace never matches — and survives the scrub that exists to remove it."""
    if isinstance(obj, str):
        return redact(obj, accounts)
    if isinstance(obj, dict):
        return {k: redact_obj(v, accounts) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_obj(v, accounts) for v in obj]
    if isinstance(obj, tuple):
        return tuple(redact_obj(v, accounts) for v in obj)
    return obj


def public(surfaces: list[Surface], accounts: list[Account]) -> dict:
    """The API-safe view. `has_password` tells the UI whether one is set without disclosing it.

    `ref` is the account's index in the STORED list — a server-issued identifier, not a caller's
    claim. A name is something any caller can assert about itself; it proves nothing about which
    stored record (if any) a row actually is. `ref` is what `put_surfaces` trusts to let a renamed
    account's password follow it, precisely because the caller cannot manufacture one — it can only
    echo back a value this same response handed it."""
    return {
        "surfaces": [asdict(s) for s in surfaces],
        "accounts": [{"ref": i, "name": a.name, "username": a.username, "sign_in_url": a.sign_in_url,
                      "has_password": bool(a.password)} for i, a in enumerate(accounts)],
    }
