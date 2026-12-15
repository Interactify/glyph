import json
import pytest

from glyph.knowledge.blueprint import BlueprintStore
from glyph.knowledge.scope_draft import make_drafter
from glyph.persistence.db import Database


class _T:
    def __init__(self, c):
        self.content = c


class FakeLLM:
    def __init__(self, c):
        self._c = c
        self.seen = None

    async def complete(self, m, t, on_token=None):
        self.seen = m[-1]["content"]
        return _T(self._c)


DESCRIPTION = ("A webshop for board games, aimed at families with kids. Built in Next.js. "
               "It should feel warm and playful.")


async def _draft(payload, text=DESCRIPTION):
    return await make_drafter(FakeLLM(payload))(text)


@pytest.mark.asyncio
async def test_maps_a_clean_object_onto_the_canonical_keys():
    got = await _draft(json.dumps({
        "purpose": "Sell board games online",
        "audience": "Families with children",
        "technology": "Next.js",
        "design": "Warm and playful",
    }))
    assert got["purpose"] == "Sell board games online"
    assert set(got) == {"purpose", "audience", "technology", "design"}


@pytest.mark.asyncio
async def test_omitted_dimensions_stay_missing():
    # a blank line is useful; an invented deadline is harmful, so the drafter must not fill gaps
    got = await _draft(json.dumps({"purpose": "Sell board games"}))
    assert set(got) == {"purpose"}


@pytest.mark.asyncio
async def test_salvages_the_object_from_surrounding_prose():
    payload = "Sure! Here it is:\n" + json.dumps({"purpose": "Sell games"}) + "\nLet me know."
    assert (await _draft(payload))["purpose"] == "Sell games"


@pytest.mark.asyncio
async def test_placeholder_answers_are_treated_as_missing():
    got = await _draft(json.dumps({"purpose": "Sell games", "audience": "unknown",
                                   "technology": "N/A", "design": ""}))
    assert set(got) == {"purpose"}


@pytest.mark.asyncio
async def test_a_list_value_is_joined_rather_than_dropped():
    got = await _draft(json.dumps({"features": ["Cart", "Checkout", "Search"]}))
    assert got["features"] == "Cart, Checkout, Search"


@pytest.mark.asyncio
async def test_labels_and_legacy_danish_keys_still_resolve():
    got = await _draft(json.dumps({"Purpose / Goals": "Sell games", "maalgruppe": "Families"}))
    assert got == {"purpose": "Sell games", "audience": "Families"}


@pytest.mark.asyncio
async def test_unusable_output_yields_nothing_rather_than_guessing():
    assert await _draft("I cannot determine the scope.") == {}
    assert await _draft("[1, 2, 3]") == {}
    assert await _draft("{ not json") == {}


@pytest.mark.asyncio
async def test_an_empty_description_never_calls_the_model():
    llm = FakeLLM(json.dumps({"purpose": "invented"}))
    assert await make_drafter(llm)("   ") == {}
    assert llm.seen is None


@pytest.mark.asyncio
async def test_values_are_capped():
    got = await _draft(json.dumps({"purpose": "x" * 900}))
    assert len(got["purpose"]) <= 400


# ---- persistence + the API ----------------------------------------------
def test_guessed_persists_and_old_scope_files_read_as_stated(tmp_path):
    s = BlueprintStore(str(tmp_path))
    s.set_scope("s1", "purpose", "drafted", guessed=True)
    s.set_scope("s1", "audience", "typed by hand")
    covered = {c["key"]: c for c in s.scope_status("s1")["covered"]}
    assert covered["purpose"]["guessed"] is True
    assert covered["audience"]["guessed"] is False

    # a scope file written before drafting existed has no flag at all
    raw = json.loads(s._scope_path("s1").read_text())
    del raw["purpose"]["guessed"]
    s._scope_path("s1").write_text(json.dumps(raw))
    again = {c["key"]: c for c in s.scope_status("s1")["covered"]}
    assert again["purpose"]["guessed"] is False


@pytest.fixture
async def session(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    try:
        yield server, str(tmp_path / "app" / "p1")
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_draft_endpoint_fills_what_it_can_and_marks_it(session, monkeypatch):
    server, proj = session
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: FakeLLM(json.dumps(
        {"purpose": "Sell board games", "audience": "Families"})))
    res = await server.draft_scope("s1", server.ScopeDraft(description=DESCRIPTION))
    assert res["ok"] and res["drafted"] == ["audience", "purpose"]
    dims = {d["key"]: d for d in res["dimensions"]}
    assert dims["purpose"]["status"] == "covered" and dims["purpose"]["guessed"] is True
    assert dims["features"]["status"] == "missing"          # not invented


@pytest.mark.asyncio
async def test_draft_endpoint_needs_a_description(session):
    server, _ = session
    assert (await server.draft_scope("s1", server.ScopeDraft(description="  ")))["ok"] is False


@pytest.mark.asyncio
async def test_a_failing_model_still_leaves_a_usable_scope(session, monkeypatch):
    server, _ = session

    class Boom:
        async def complete(self, *a, **k):
            raise RuntimeError("model offline")
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: Boom())
    res = await server.draft_scope("s1", server.ScopeDraft(description=DESCRIPTION))
    assert res["ok"] and res["drafted"] == []
    assert all(d["status"] == "missing" for d in res["dimensions"])


@pytest.mark.asyncio
async def test_patch_corrects_a_line_and_clears_the_guess(session, monkeypatch):
    server, _ = session
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: FakeLLM(
        json.dumps({"purpose": "model's version"})))
    await server.draft_scope("s1", server.ScopeDraft(description=DESCRIPTION))

    res = await server.patch_scope("s1", "purpose", server.ScopeEdit(value="MY version"))
    dims = {d["key"]: d for d in res["dimensions"]}
    assert dims["purpose"]["value"] == "MY version" and dims["purpose"]["guessed"] is False


@pytest.mark.asyncio
async def test_patch_can_mark_a_dimension_not_applicable(session):
    server, _ = session
    res = await server.patch_scope("s1", "design", server.ScopeEdit(value="", skipped=True))
    dims = {d["key"]: d for d in res["dimensions"]}
    assert dims["design"]["status"] == "skipped"


@pytest.mark.asyncio
async def test_patch_rejects_an_unknown_dimension(session):
    server, _ = session
    res = await server.patch_scope("s1", "vibes", server.ScopeEdit(value="x"))
    assert res["ok"] is False and "unknown scope dimension" in res["error"]


@pytest.mark.asyncio
async def test_a_completed_review_satisfies_the_planning_gate(session, monkeypatch):
    """The whole point: once the review is done, task_write's existing scope gate opens."""
    server, proj = session
    from glyph.knowledge.scope import SCOPE_DIMENSIONS
    monkeypatch.setattr(server, "build_llm", lambda *a, **k: FakeLLM(json.dumps(
        {k: f"value for {k}" for k, _ in SCOPE_DIMENSIONS[:5]})))
    await server.draft_scope("s1", server.ScopeDraft(description=DESCRIPTION))
    for key, _ in SCOPE_DIMENSIONS[5:]:
        await server.patch_scope("s1", key, server.ScopeEdit(value="", skipped=True))
    assert BlueprintStore(proj).scope_complete("s1") is True
