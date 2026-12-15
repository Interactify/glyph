# tests/backend/test_project_facts.py
import json

import pytest

from glyph.knowledge.project_facts import Fact, ProjectFacts, ask_once


# ---- ProjectFacts: get / set / forget / describe ---------------------------

def test_set_then_get_roundtrip(tmp_path):
    facts = ProjectFacts(str(tmp_path))
    fact = facts.set("website_part", "marketing-site", source="asked")
    assert fact.key == "website_part"
    assert fact.value == "marketing-site"
    assert fact.source == "asked"
    assert fact.at  # a UTC ISO date was stamped

    got = facts.get("website_part")
    assert got == fact


def test_get_missing_key_returns_none(tmp_path):
    facts = ProjectFacts(str(tmp_path))
    assert facts.get("nope") is None


def test_set_persists_across_instances(tmp_path):
    ProjectFacts(str(tmp_path)).set("k", "v", source="derived:file-count")
    reloaded = ProjectFacts(str(tmp_path)).get("k")
    assert reloaded.value == "v"
    assert reloaded.source == "derived:file-count"


def test_forget_removes_the_fact(tmp_path):
    facts = ProjectFacts(str(tmp_path))
    facts.set("k", "v", source="asked")
    facts.forget("k")
    assert facts.get("k") is None


def test_forget_missing_key_is_a_no_op(tmp_path):
    facts = ProjectFacts(str(tmp_path))
    facts.forget("never-set")  # must not raise


def test_describe_asked():
    fact = Fact(key="k", value="v", source="asked", at="2026-09-24")
    assert ProjectFacts(".").describe(fact) == "the person said on 2026-09-24"


def test_describe_derived():
    fact = Fact(key="k", value="v", source="derived:page-count", at="2026-09-24")
    assert ProjectFacts(".").describe(fact) == "derived from page-count"


# ---- atomic writes + corruption handling -----------------------------------

def test_write_is_atomic_no_tmp_file_left_behind(tmp_path):
    facts = ProjectFacts(str(tmp_path))
    facts.set("k", "v", source="asked")
    leftover = list(tmp_path.glob("*.tmp"))
    assert leftover == []
    assert (tmp_path / "project_facts.json").is_file()


def test_corrupt_file_reads_as_empty_not_crash(tmp_path):
    path = tmp_path / "project_facts.json"
    path.write_text("{not valid json", encoding="utf-8")
    facts = ProjectFacts(str(tmp_path))
    assert facts.get("anything") is None


def test_corrupt_file_is_backed_up_not_silently_overwritten(tmp_path):
    path = tmp_path / "project_facts.json"
    path.write_text("{not valid json", encoding="utf-8")
    facts = ProjectFacts(str(tmp_path))
    facts.get("anything")  # triggers quarantine of the corrupt file

    bak = tmp_path / "project_facts.json.bak"
    assert bak.is_file()
    assert bak.read_text(encoding="utf-8") == "{not valid json"


def test_existing_bak_is_not_clobbered_by_a_second_corruption(tmp_path):
    bak = tmp_path / "project_facts.json.bak"
    bak.write_text("first corruption", encoding="utf-8")
    path = tmp_path / "project_facts.json"
    path.write_text("second corruption", encoding="utf-8")

    facts = ProjectFacts(str(tmp_path))
    facts.get("anything")

    assert bak.read_text(encoding="utf-8") == "first corruption"
    # ...and the second is not lost either: it gets its own numbered backup
    assert (tmp_path / "project_facts.json.bak.1").read_text(encoding="utf-8") == "second corruption"


def test_every_corruption_is_kept(tmp_path):
    path = tmp_path / "project_facts.json"
    for n in range(3):
        path.write_text(f"corruption {n}", encoding="utf-8")
        ProjectFacts(str(tmp_path)).get("anything")
    kept = sorted(p.read_text(encoding="utf-8") for p in tmp_path.glob("project_facts.json.bak*"))
    assert kept == ["corruption 0", "corruption 1", "corruption 2"]


def test_a_file_that_is_not_utf8_reads_as_empty_and_is_kept(tmp_path):
    path = tmp_path / "project_facts.json"
    path.write_bytes(b"\xff\xfe{\x00bad")
    facts = ProjectFacts(str(tmp_path))
    assert facts.get("anything") is None
    assert (tmp_path / "project_facts.json.bak").read_bytes() == b"\xff\xfe{\x00bad"
    facts.set("k", "v", source="asked")
    assert ProjectFacts(str(tmp_path)).get("k").value == "v"


def test_set_recovers_cleanly_after_corruption(tmp_path):
    path = tmp_path / "project_facts.json"
    path.write_text("{not valid json", encoding="utf-8")
    facts = ProjectFacts(str(tmp_path))
    fact = facts.set("k", "v", source="asked")
    assert fact.value == "v"
    assert facts.get("k").value == "v"


def test_facts_file_is_valid_json_on_disk(tmp_path):
    ProjectFacts(str(tmp_path)).set("k", "v", source="asked")
    data = json.loads((tmp_path / "project_facts.json").read_text(encoding="utf-8"))
    assert data["k"]["value"] == "v"
    assert data["k"]["source"] == "asked"


# ---- ask_once ---------------------------------------------------------------

@pytest.mark.asyncio
async def test_ask_once_returns_remembered_answer_without_asking(tmp_path):
    facts = ProjectFacts(str(tmp_path))
    facts.set("website_part", "site", source="asked")

    calls = []

    async def asker(question, options):
        calls.append((question, options))
        return "should-not-be-used"

    result = await ask_once(facts, "website_part", "Which part is the website?", ["site", "api"],
                            asker=asker)
    assert result.value == "site"
    assert calls == []  # never asked — a good remembered answer needs no question


@pytest.mark.asyncio
async def test_ask_once_asks_when_nothing_remembered(tmp_path):
    facts = ProjectFacts(str(tmp_path))

    async def asker(question, options):
        return "site"

    result = await ask_once(facts, "website_part", "Which part is the website?", ["site", "api"],
                            asker=asker)
    assert result.value == "site"
    assert result.source == "asked"
    assert facts.get("website_part").value == "site"


@pytest.mark.asyncio
async def test_ask_once_reasks_when_remembered_answer_is_contradicted(tmp_path):
    facts = ProjectFacts(str(tmp_path))
    facts.set("website_part", "old-site", source="asked")

    async def asker(question, options):
        return "new-site"

    # the part named "old-site" no longer exists
    result = await ask_once(facts, "website_part", "Which part is the website?",
                            ["new-site", "api"], asker=asker,
                            still_true=lambda v: v == "new-site")
    assert result.value == "new-site"
    assert facts.get("website_part").value == "new-site"


@pytest.mark.asyncio
async def test_ask_once_puts_recommended_option_first_and_marks_it(tmp_path):
    facts = ProjectFacts(str(tmp_path))
    seen = {}

    async def asker(question, options):
        seen["options"] = options
        return options[0]

    await ask_once(facts, "website_part", "Which part is the website?",
                   ["api", "site", "docs"], asker=asker, recommended="site")
    assert seen["options"][0].startswith("site")
    assert "(recommended)" in seen["options"][0]
    # the other options are still offered, unmarked
    assert "api" in seen["options"]
    assert "docs" in seen["options"]


@pytest.mark.asyncio
async def test_ask_once_stores_recommended_value_without_the_marker(tmp_path):
    facts = ProjectFacts(str(tmp_path))

    async def asker(question, options):
        return options[0]  # picks the recommended, marked option

    result = await ask_once(facts, "website_part", "Which part is the website?",
                            ["api", "site"], asker=asker, recommended="site")
    assert result.value == "site"  # marker stripped before storing


@pytest.mark.asyncio
async def test_ask_once_returns_none_when_no_asker(tmp_path):
    facts = ProjectFacts(str(tmp_path))
    result = await ask_once(facts, "website_part", "Which part is the website?",
                            ["site", "api"], asker=None)
    assert result is None
    assert facts.get("website_part") is None  # nothing guessed, nothing stored


@pytest.mark.asyncio
async def test_ask_once_returns_none_when_answer_is_empty(tmp_path):
    facts = ProjectFacts(str(tmp_path))

    async def asker(question, options):
        return ""

    result = await ask_once(facts, "website_part", "Which part is the website?",
                            ["site", "api"], asker=asker)
    assert result is None
    assert facts.get("website_part") is None


@pytest.mark.asyncio
async def test_ask_once_returns_none_when_answer_is_none(tmp_path):
    facts = ProjectFacts(str(tmp_path))

    async def asker(question, options):
        return None

    result = await ask_once(facts, "website_part", "Which part is the website?",
                            ["site", "api"], asker=asker)
    assert result is None
