from glyph.agent.context import project_context_block


class _Store:
    def __init__(self, ctx): self._ctx = ctx
    def render_context(self, disabled=None, max_chars=None): return self._ctx


def test_block_combines_role_memory_and_marked_brief():
    out = project_context_block("Du er en hjælpsom assistent.",
                                _Store("## Ting du ved\n- prod-host er web1"),
                                "Mina Barbershop, Øverødvej 9A, Holte.")
    assert "Du er en hjælpsom assistent." in out
    assert "prod-host er web1" in out
    assert "PROJECT BRIEF" in out                 # the brief is clearly marked authoritative
    assert "Mina Barbershop" in out


def test_block_omits_empty_parts():
    out = project_context_block("", _Store(""), "")
    assert out == ""


def test_block_brief_only():
    out = project_context_block("", _Store(""), "Fakta: X.")
    assert "PROJECT BRIEF" in out and "Fakta: X." in out


def test_the_block_is_two_named_contributors():
    """`memory` and `brief` are separate rows of a run's bill, so each can say what it costs; the
    joined block is exactly those rows rendered after the role."""
    from glyph.agent.context import add_project_context
    from glyph.agent.manifest import Manifest
    m = Manifest()
    add_project_context(m, _Store("## Ting du ved\n- prod-host er web1"), "Fakta: X.")
    assert m.names() == ["memory", "brief"]
    assert "PROJECT BRIEF" in m.contributors()[1].text
    assert project_context_block("R.", _Store("## Ting du ved\n- prod-host er web1"), "Fakta: X.") \
        == "R.\n\n" + m.render()


def test_empty_memory_and_brief_add_nothing():
    from glyph.agent.context import add_project_context
    from glyph.agent.manifest import Manifest
    m = Manifest()
    add_project_context(m, _Store(""), "  ")
    assert m.names() == []
