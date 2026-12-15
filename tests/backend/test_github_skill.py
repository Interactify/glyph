from glyph.builtin import builtin_skills


def test_github_skill_present_and_points_at_the_tool():
    s = {x.name: x for x in builtin_skills()}
    assert "Working with GitHub" in s
    body = s["Working with GitHub"].body.lower()
    assert "github" in body and "clone" in body and "mcp_search" not in body
    # tells the model push may be gated
    assert "push" in body
