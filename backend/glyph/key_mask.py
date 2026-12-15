"""One way every stored key is shown and saved back.

GET never returns a key: a mask stands in for one that is set, "" for one that is not, beside a
`<field>_set` flag. A PUT that sends the mask back (or nothing) means "unchanged"; "" clears it; any
other value replaces it. The Settings screen, the CLI and older clients all round-trip what GET gave
them, so this is what keeps a save from either leaking a key or wiping it.
"""
from __future__ import annotations

#: Shown in place of a stored key. A PUT that sends it back means "unchanged".
KEY_MASK = "••••••••"


def masked(value: str | None) -> str:
    """What a client is shown for a stored key."""
    return KEY_MASK if value else ""


def unmasked(sent: str | None, stored: str | None) -> str:
    """The key to store after a save that sent `sent`: the stored one for None or the mask."""
    if sent is None or sent == KEY_MASK:
        return stored or ""
    return sent.strip()
