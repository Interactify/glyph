import pytest

from glyph.persistence.db import Database


@pytest.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "glyph.db"))
    yield d
    await d.conn.close()


async def test_gauntlet_defaults_to_off_with_a_round_cap(db):
    """Off by default — it costs real model rounds, so it must be opt-in."""
    cfg = await db.get_gauntlet("p1")
    assert cfg["enabled"] is False
    assert cfg["max_rounds"] == 3
    assert cfg["reference_kind"] == "" and cfg["reference_value"] == ""


async def test_gauntlet_config_round_trips(db):
    await db.set_gauntlet("p1", enabled=True, reference_kind="research",
                          reference_value="Diablo 2", tier="AAA", max_rounds=5)
    cfg = await db.get_gauntlet("p1")
    assert cfg["enabled"] is True and cfg["reference_kind"] == "research"
    assert cfg["reference_value"] == "Diablo 2" and cfg["tier"] == "AAA" and cfg["max_rounds"] == 5


async def test_turning_it_off_persists(db):
    """The off switch is read at the start of every round — it must actually stick."""
    await db.set_gauntlet("p1", enabled=True, reference_value="x")
    await db.set_gauntlet("p1", enabled=False)
    cfg = await db.get_gauntlet("p1")
    assert cfg["enabled"] is False
    assert cfg["reference_value"] == "x"        # switching off doesn't discard the configured bar


async def test_partial_updates_leave_other_fields_alone(db):
    await db.set_gauntlet("p1", enabled=True, reference_value="Diablo 2", max_rounds=4)
    await db.set_gauntlet("p1", tier="AAA")
    cfg = await db.get_gauntlet("p1")
    assert cfg["reference_value"] == "Diablo 2" and cfg["max_rounds"] == 4 and cfg["tier"] == "AAA"


async def test_purge_clears_the_gauntlet_bar(db):
    """Re-adding a repo must not resurrect the old quality bar."""
    await db.create_project("github__a__b", "a/b")
    await db.set_gauntlet("github__a__b", enabled=True, reference_value="Diablo 2")
    await db.purge_repo_state("a__b", "github__a__b")
    assert (await db.get_gauntlet("github__a__b"))["enabled"] is False
