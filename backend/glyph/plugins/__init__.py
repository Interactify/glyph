"""Capabilities declared as plugins (docs/harness.md law 8). See contract.py and builtin.py.

`declared()` is the live list of plugins; `PLUGINS` is the declarations' tuple as imported, kept for
reading, not for listing (a listing calls `declared()`).

A capability with code of its own lives in a PACKAGE, `glyph/plugins/<name>/` (packages.py): its
declaration, its code, and optionally its routes, settings, lifespan work and skills, which the
server finds through `packages.discover()`."""
from glyph.plugins.builtin import PLUGINS
from glyph.plugins.contract import (SLOTS, Plugin, RunFacts, active, contributors, declared,
                                    evidence_tools, gated_off, price)

__all__ = ["PLUGINS", "SLOTS", "Plugin", "RunFacts", "active", "contributors", "declared",
           "evidence_tools", "gated_off", "price"]
