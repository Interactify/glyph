# tests/backend/test_scope_store.py
from glyph.knowledge.blueprint import BlueprintStore
from glyph.knowledge.scope import SCOPE_DIMENSIONS


def test_scope_dimensions_has_eight():
    keys = [k for k, _ in SCOPE_DIMENSIONS]
    assert len(keys) == 8 and "purpose" in keys and "scope_boundaries" in keys


def test_scope_status_and_complete(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    assert s.scope_status("s1")["missing"]            # all missing initially
    assert s.scope_complete("s1") is False
    for k, _ in SCOPE_DIMENSIONS:
        s.set_scope("s1", k, f"answer-{k}")
    assert s.scope_status("s1")["missing"] == [] and s.scope_complete("s1") is True
    assert s.get_scope("s1")["purpose"]["value"] == "answer-purpose"


def test_scope_status_covered_carries_values(tmp_path):
    """scope_status must expose the RECORDED value (and skipped flag) for each covered
    dimension, so the agent can read back what it scoped — not just which keys are covered.
    (Root cause of "I don't have access to the actual values for each dimension".)"""
    s = BlueprintStore(str(tmp_path / "p"))
    s.set_scope("s1", "purpose", "Build a portfolio site")
    s.set_scope("s1", "design", "minimal", skipped=True)
    covered = s.scope_status("s1")["covered"]
    by_key = {c["key"]: c for c in covered}
    assert by_key["purpose"]["value"] == "Build a portfolio site"
    assert by_key["purpose"]["skipped"] is False
    assert by_key["purpose"]["label"] == "Purpose / Goals"
    assert by_key["design"]["value"] == "minimal"
    assert by_key["design"]["skipped"] is True


def test_scope_skip_counts_as_covered(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    for k, _ in SCOPE_DIMENSIONS:
        s.set_scope("s1", k, "x")
    s.set_scope("s1", "design", "n/a", skipped=True)
    assert s.scope_complete("s1") is True
    assert s.get_scope("s1")["design"]["skipped"] is True


def test_scope_persists_json_and_md(tmp_path):
    import os
    s = BlueprintStore(str(tmp_path / "p"))
    s.set_scope("s1", "purpose", "build a website")
    assert os.path.isfile(tmp_path / "p" / "scope" / "s1.json")
    assert "build a website" in open(tmp_path / "p" / "scope" / "s1.md", encoding="utf-8").read()
