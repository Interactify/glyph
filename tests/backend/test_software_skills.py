from glyph.builtin import builtin_skills

EXPECTED = {
    "Software development", "Test-driven development", "Systematic debugging",
    "Verifying before done", "Requesting code review", "Simplify code", "Spike",
}


def test_builtin_includes_the_software_development_skill_set():
    names = {s.name for s in builtin_skills()}
    assert EXPECTED <= names


def test_software_development_skill_demands_verification():
    sd = next(s for s in builtin_skills() if s.name == "Software development")
    body = sd.body.lower()
    assert "test" in body
    assert "verify" in body


def test_verifying_before_done_skill_present_and_about_evidence():
    v = next(s for s in builtin_skills() if s.name == "Verifying before done")
    body = v.body.lower()
    assert "done" in body and ("output" in body or "evidence" in body)


def test_coherence_skills_present():
    names = {s.name for s in builtin_skills()}
    # renamed from "Microservice boundaries": the layer is about modularity, not about running
    # each part as its own service — the old name kept pulling the design toward deployment.
    assert {"Document as you work", "Component boundaries"} <= names
