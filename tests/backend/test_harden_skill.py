from glyph.knowledge.store import _slug
from glyph.builtin import builtin_skills


def test_harden_skill_present_and_slugs_to_harden():
    skills = {_slug(s.name): s for s in builtin_skills()}
    assert "harden" in skills
    body = skills["harden"].body.lower()
    # the procedure must mention the load-bearing gate steps
    assert "branch" in body
    assert "regression test" in body or "failing test" in body
    assert "scope" in body or "minimal" in body


def test_harden_skill_refuses_a_test_that_only_restates_a_manifest_change():
    """A scanner-detected declarative finding (a dependency advisory, a pin, a style rule) has no
    behaviour to assert. The skill used to allow "rely on the audit re-scan instead" as a soft
    fallback, and runs improvised version-assert tests anyway."""
    body = {_slug(s.name): s for s in builtin_skills()}["harden"].body.lower()
    assert "version number" in body          # names the thing not to assert
    assert "no test" in body or "not write a test" in body
    assert "build" in body                   # the check that catches what a pin actually risks
