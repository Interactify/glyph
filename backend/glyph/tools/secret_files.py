"""Which files hold secrets: what a judge (the verifier, the second opinion) is never given to read.

A judge checks work; it has no business with the keys the work runs on. The first live run of the
document verifier read `DB_PASSWORD` out of a project's `.env` on its own and queried the project's
database with it (2026-10-17) — read-only, and still nothing anyone had asked for. Named by
convention, for any project: env files (not their `.example`/`.sample`/`.dist`/`.template`), private
keys and keystores, credential and secret files, the per-user auth files of git, npm, pip, netrc and
Postgres, and composer's `auth.json`.
"""
from __future__ import annotations

import re

_SECRET_FILE = re.compile(
    r"(?:^|[\s/'\"=<:(`])"
    r"(\.env(?:\.(?!(?:example|sample|dist|template|defaults?)\b)[\w-]+)?"
    r"|\.netrc|\.pgpass|\.npmrc|\.pypirc|\.git-credentials"
    r"|id_(?:rsa|ed25519|ecdsa|dsa)"
    r"|[\w.-]+\.(?:pem|key|p12|pfx|keystore|jks)"
    r"|credentials(?:\.json)?|secrets?\.(?:ya?ml|json|env|toml)|auth\.json)"
    r"(?=$|[\s'\";|&)<>`])")

SECRET_REFUSAL = ("A judge does not read secret files ({name}): environment files, keys and "
                  "credentials are not evidence about the work. Check the claim another way — or "
                  "record it as could_not_check and say why.")


def names_secret_file(text: str) -> str:
    """The first secret file `text` (a command, or a path) names — "" when it names none."""
    m = _SECRET_FILE.search(text or "")
    return m.group(1) if m else ""
