# tests/backend/test_scope_alias.py
"""TDD tests for English scope dimension keys + alias resolution (Task 1)."""
import pytest
from glyph.knowledge.scope import resolve_scope_dimension, SCOPE_DIMENSIONS, SCOPE_KEYS
from glyph.builtin.tools import ScopeSetTool, ScopeSetArgs, ScopeStatusTool, ScopeStatusArgs
from glyph.knowledge.blueprint import BlueprintStore


# ---------------------------------------------------------------------------
# resolve_scope_dimension
# ---------------------------------------------------------------------------

def test_resolve_old_danish_key_formaal():
    assert resolve_scope_dimension("formaal") == "purpose"


def test_resolve_old_danish_label_formaal_maal():
    assert resolve_scope_dimension("formål/mål") == "purpose"


def test_resolve_danish_label_strip():
    assert resolve_scope_dimension("formål") == "purpose"


def test_resolve_english_key():
    assert resolve_scope_dimension("purpose") == "purpose"


def test_resolve_english_label_with_whitespace():
    assert resolve_scope_dimension("Purpose ") == "purpose"


def test_resolve_unknown_returns_none():
    assert resolve_scope_dimension("bogus") is None


def test_resolve_all_new_english_keys():
    for key in ["purpose", "audience", "features", "content", "technology",
                 "design", "success_criteria", "scope_boundaries"]:
        assert resolve_scope_dimension(key) == key


def test_resolve_old_danish_maalgruppe():
    assert resolve_scope_dimension("maalgruppe") == "audience"


def test_resolve_old_danish_succeskriterier():
    assert resolve_scope_dimension("succeskriterier") == "success_criteria"


def test_resolve_old_danish_scope_graenser():
    assert resolve_scope_dimension("scope_graenser") == "scope_boundaries"


def test_scope_keys_are_english():
    keys = {k for k, _ in SCOPE_DIMENSIONS}
    assert "purpose" in keys and "audience" in keys
    assert "formaal" not in keys and "maalgruppe" not in keys


# ---------------------------------------------------------------------------
# scope_set via alias
# ---------------------------------------------------------------------------

class _FakeDB:
    def __init__(self, working_dir=""): self._wd = working_dir
    async def get_session(self, sid): return {"id": sid, "working_dir": self._wd}


def _wire(tool, fallback_dir, working_dir=""):
    tool.db = _FakeDB(working_dir)
    tool.session_id = "s1"
    tool.fallback_dir = fallback_dir
    return tool


async def test_scope_set_danish_label_resolves(tmp_path):
    """scope_set(dimension='formål/mål') should succeed by resolving to 'purpose'."""
    t = _wire(ScopeSetTool(), str(tmp_path / "g"))
    res = await t.run(ScopeSetArgs(dimension="formål/mål", value="build a website"))
    assert res["ok"] is True, res.get("error")


async def test_scope_set_bogus_lists_valid_keys(tmp_path):
    """scope_set(dimension='bogus') should error with the list of valid English keys."""
    t = _wire(ScopeSetTool(), str(tmp_path / "g"))
    res = await t.run(ScopeSetArgs(dimension="bogus", value="x"))
    assert res["ok"] is False
    # error should mention valid English keys
    assert "purpose" in res["error"]
    assert "audience" in res["error"]


async def test_scope_set_bogus_no_longer_danish_error(tmp_path):
    """Old Danish error message 'ukendt dimension' is replaced."""
    t = _wire(ScopeSetTool(), str(tmp_path / "g"))
    res = await t.run(ScopeSetArgs(dimension="bogus", value="x"))
    # Should list valid keys now
    assert "Valid" in res["error"] or "valid" in res["error"]


# ---------------------------------------------------------------------------
# scope_status return shape: covered=[key], missing=[{key, label}]
# ---------------------------------------------------------------------------

async def test_scope_status_shape(tmp_path):
    """scope_status returns covered as list of {key, label, value, skipped} dicts, missing as {key, label} dicts."""
    set_t = _wire(ScopeSetTool(), str(tmp_path / "g"))
    await set_t.run(ScopeSetArgs(dimension="purpose", value="build a site"))
    res = await _wire(ScopeStatusTool(), str(tmp_path / "g")).run(ScopeStatusArgs())
    assert any(c["key"] == "purpose" for c in res["covered"])
    assert isinstance(res["missing"], list)
    # missing items have key + label
    missing_keys = [m["key"] for m in res["missing"]]
    assert "audience" in missing_keys
    missing_item = next(m for m in res["missing"] if m["key"] == "audience")
    assert "label" in missing_item and isinstance(missing_item["label"], str)


# ---------------------------------------------------------------------------
# Old stored Danish-keyed scope data still reads
# ---------------------------------------------------------------------------

def test_old_danish_stored_data_reads(tmp_path):
    """BlueprintStore.scope_status resolves old Danish-keyed stored data via alias map."""
    s = BlueprintStore(str(tmp_path / "p"))
    # Simulate old data stored under Danish keys
    s.set_scope("s1", "formaal", "byg et website")  # old Danish key stored directly
    # scope_status should see "purpose" as covered (alias resolution) AND read back its value
    status = s.scope_status("s1")
    purpose = next((c for c in status["covered"] if c["key"] == "purpose"), None)
    assert purpose is not None and purpose["value"] == "byg et website"
