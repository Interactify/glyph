"""An autonomy level you set has to be the one that is used.

`get_improve_config` hardcoded nine category names and returned `{c: stored.get(c, 'propose')
for c in cats}` — so a level stored for any OTHER category was DROPPED on read. The board renders a
clickable pill for fourteen. Five of them (build, health, issue, initiative, integration) took the
click, wrote the row, and read back 'propose'.

Both directions hurt, and one is a safety setting: a person sets `health` to `manual` to stop Glyph
touching it, the pill springs back, and "Fix all" dispatches those fixes anyway.
"""
from glyph.persistence.db import Database


async def _db(tmp_path):
    d = await Database.connect(str(tmp_path / "db.sqlite"))
    await d.create_project("p1", "P")
    return d


async def test_a_level_set_on_any_category_the_board_shows_is_read_back(tmp_path):
    d = await _db(tmp_path)
    for cat in ("build", "health", "issue", "initiative", "integration"):
        await d.set_improve_autonomy("p1", cat, "manual")

    cfg = await d.get_improve_config("p1")

    for cat in ("build", "health", "issue", "initiative", "integration"):
        assert cfg.get(cat) == "manual", f"{cat} was set to manual and read back {cfg.get(cat)!r}"


async def test_every_category_the_board_shows_has_a_default(tmp_path):
    d = await _db(tmp_path)
    cfg = await d.get_improve_config("p1")
    for cat in ("build", "bugfix", "security", "dependencies", "performance", "ui", "ux", "design",
                "improvement", "research", "health", "initiative", "issue", "integration"):
        assert cfg.get(cat) == "propose", f"{cat} missing from the config the board reads"


async def test_a_level_stored_for_something_unknown_is_not_thrown_away(tmp_path):
    """A category added to the board later must not need a matching edit here to work at all."""
    d = await _db(tmp_path)
    await d.set_improve_autonomy("p1", "something-new", "auto")
    assert (await d.get_improve_config("p1")).get("something-new") == "auto"


