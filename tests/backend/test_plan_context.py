from glyph.knowledge.components import Component
from glyph.knowledge.plan_context import plan_context_block


def _scope(**values):
    return [{"key": k, "label": k.title(), "value": v, "skipped": False}
            for k, v in values.items()]


def test_scope_values_are_stated_verbatim():
    out = plan_context_block(_scope(purpose="Sell board games", technology="Next.js"), [])
    assert "RECORDED SCOPE" in out
    assert "Sell board games" in out and "Next.js" in out
    assert "do not re-ask" in out


def test_skipped_dimensions_are_omitted():
    scope = _scope(purpose="x") + [{"key": "design", "label": "Design", "value": "", "skipped": True}]
    out = plan_context_block(scope, [])
    assert "Design" not in out


def test_components_listed_with_paths_and_deps():
    comps = [Component(id="api", name="Api", purpose="serves http", paths=["src/api"],
                       depends_on=["core"]),
             Component(id="core", name="Core", purpose="shared types", paths=["src/core"],
                       kind="kernel")]
    out = plan_context_block(_scope(purpose="x"), comps)
    assert "every component needs at least one task" in out
    assert "- api: serves http" in out and "[paths: src/api]" in out and "[uses: core]" in out
    assert "- core (shared)" in out


def test_components_can_be_excluded_for_the_components_phase():
    comps = [Component(id="api", name="Api", paths=["src/api"])]
    out = plan_context_block(_scope(purpose="x"), comps, include_components=False)
    assert "COMPONENT MANIFEST" not in out and "RECORDED SCOPE" in out


def test_empty_inputs_yield_an_empty_block():
    assert plan_context_block([], []) == ""
    assert plan_context_block(None, None) == ""


def test_values_and_component_lists_are_capped():
    out = plan_context_block(_scope(purpose="x" * 900), [])
    assert "x" * 300 not in out                       # value clipped
    many = [Component(id=f"c{i}", name=f"C{i}", paths=[f"src/c{i}"]) for i in range(30)]
    out2 = plan_context_block(_scope(purpose="p"), many)
    assert "… and 10 more" in out2


def test_deterministic():
    comps = [Component(id="api", name="Api", paths=["src/api"])]
    assert plan_context_block(_scope(a="1", b="2"), comps) == \
        plan_context_block(_scope(a="1", b="2"), comps)
