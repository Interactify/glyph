"""The prompt events, one list for the backend and the frontend (A3 final review M6).

The engine keeps the event types that wait for a person (`_PROMPT_EVENT_TYPES`) so a refresh can show
them again. The frontend applies those same types the moment they arrive instead of on the next
animation frame (frontend/src/lib/serverEvents.ts). Two hand-kept copies drift: a prompt type added
here would silently wait for a frame there — or pile up behind a minimised window.

So the frontend reads the backend's set from a generated file, and this test is what keeps that file
true. Regenerate it after changing the set:

    GLYPH_WRITE_PROMPT_EVENTS=1 pytest tests/backend/test_prompt_events_shared_with_frontend.py
"""

import json
import os
from pathlib import Path

from glyph.agent.engine import _PROMPT_EVENT_TYPES

GENERATED = Path(__file__).resolve().parents[2] / "frontend" / "src" / "lib" / "promptEvents.generated.json"


def _expected() -> str:
    return json.dumps(sorted(_PROMPT_EVENT_TYPES), indent=2) + "\n"


def test_the_frontend_reads_the_engines_prompt_events():
    if os.environ.get("GLYPH_WRITE_PROMPT_EVENTS"):
        GENERATED.write_text(_expected(), encoding="utf-8")
    assert GENERATED.exists(), f"{GENERATED} is missing — regenerate it (see this module's docstring)"
    assert GENERATED.read_text(encoding="utf-8") == _expected(), (
        "frontend/src/lib/promptEvents.generated.json differs from engine._PROMPT_EVENT_TYPES — "
        "regenerate it (see this module's docstring)"
    )
