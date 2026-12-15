from glyph import server


def _reset(monkeypatch, **over):
    """Reset LLM_SETTINGS to test defaults, with optional overrides.
    Uses monkeypatch to ensure teardown reverts all mutations."""
    defaults = {
        "single_model": False,
        "model": "main-x",
        "utility_model": "util-y",
        "model_routing": True,
        "categories": [{"name": "kode", "model": "cat-z"}],
    }
    defaults.update(over)
    for key, value in defaults.items():
        monkeypatch.setitem(server.LLM_SETTINGS, key, value)


def test_build_llm_uses_main_model_when_single_on(monkeypatch):
    _reset(monkeypatch, single_model=True)
    assert server.build_llm("some-other-model").model == "main-x"   # role model ignored


def test_build_llm_unchanged_when_single_off(monkeypatch):
    _reset(monkeypatch, single_model=False)
    assert server.build_llm("some-other-model").model == "some-other-model"


def test_resolve_models_returns_main_pair_when_single_on(monkeypatch):
    _reset(monkeypatch, single_model=True)
    assert server.resolve_models({"category": "kode"}) == ("main-x", "main-x")   # no category swap, no utility split


def test_resolve_models_unchanged_when_single_off(monkeypatch):
    _reset(monkeypatch, single_model=False)
    # routing on + matching category -> category model; utility inherits
    assert server.resolve_models({"category": "kode"}) == ("cat-z", "util-y")


async def test_route_prompt_short_circuits_when_single_on(monkeypatch):
    _reset(monkeypatch, single_model=True)
    calls = []
    async def boom(*a, **k): calls.append(1); return "kode"
    import glyph.agent.router as router
    orig = router.route_prompt
    router.route_prompt = boom
    try:
        assert await server.route_prompt_models("do a thing", lambda e: None) is None
        assert calls == []          # the classifier LLM was NOT called
    finally:
        router.route_prompt = orig


async def test_route_prompt_unchanged_when_single_off(monkeypatch):
    _reset(monkeypatch, single_model=False)
    calls = []
    async def fake_route(*a, **k): calls.append(1); return "kode"
    import glyph.agent.router as router
    orig = router.route_prompt
    router.route_prompt = fake_route
    try:
        result = await server.route_prompt_models("do a thing", lambda e: None)
        assert result == "cat-z"
        assert calls == [1]
    finally:
        router.route_prompt = orig
