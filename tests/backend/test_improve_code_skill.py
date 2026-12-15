from glyph.knowledge.store import _slug
from glyph.builtin import builtin_skills


def test_improve_code_skill_present():
    skills = {_slug(s.name): s for s in builtin_skills()}
    assert "improve-code" in skills
    body = skills["improve-code"].body.lower()
    assert "branch" in body
    assert "test" in body                     # keep the suite green
    assert "scope" in body or "only files within" in body
