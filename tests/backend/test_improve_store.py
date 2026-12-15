# tests/backend/test_improve_store.py
from glyph.knowledge.improve import Proposal, ProposalStore

def _p(pid, cat="bugfix", status="proposed", rule_id="F401", file="pkg/a.py", line=3):
    return Proposal(id=pid, category=cat, area=file, title=f"t{pid}", rationale="r",
                    planned_change="c", tier="verifiable",
                    source={"tool": "ruff", "rule_id": rule_id, "file": file, "line": line, "severity": "low"},
                    est_risk="low", status=status)

def test_save_load_roundtrip(tmp_path):
    store = ProposalStore(str(tmp_path))
    store.save([_p("1"), _p("2")])
    got = {p.id: p for p in store.load()}
    assert set(got) == {"1", "2"} and got["1"].source["rule_id"] == "F401"

def test_replace_for_categories_keeps_dismissed_and_other_cats(tmp_path):
    store = ProposalStore(str(tmp_path))
    store.save([
        _p("old", "bugfix", "proposed", rule_id="F401", line=1),
        _p("keep", "bugfix", "dismissed", rule_id="F811", line=2),
        _p("sec", "security", "proposed", rule_id="B105", line=3),
    ])
    result = store.replace_for_categories({"bugfix"}, [_p("new", "bugfix", "proposed", rule_id="E501", line=9)])
    ids = {p.id: p.status for p in result}
    assert "old" not in ids                 # stale proposed bugfix dropped
    assert ids.get("keep") == "dismissed"   # dismissed bugfix preserved
    assert "sec" in ids                     # untouched other category
    assert ids.get("new") == "proposed"     # distinct-key fresh survives

def test_replace_for_categories_suppresses_fresh_that_collides_with_dismissed(tmp_path):
    store = ProposalStore(str(tmp_path))
    store.save([_p("dismissed-one", "bugfix", "dismissed", rule_id="F401", line=5)])
    result = store.replace_for_categories({"bugfix"}, [
        _p("collides", "bugfix", "proposed", rule_id="F401", line=5),   # same key as dismissed → suppressed
        _p("fresh", "bugfix", "proposed", rule_id="F401", line=6),      # different key → survives
    ])
    ids = {p.id: p.status for p in result}
    assert "collides" not in ids                    # a re-reported dismissed finding is suppressed
    assert ids.get("fresh") == "proposed"           # genuinely new finding survives
    assert ids.get("dismissed-one") == "dismissed"  # dismissed record retained

def test_replace_keeps_non_proposed_and_suppresses_duplicates(tmp_path):
    store = ProposalStore(str(tmp_path))
    store.save([_p("wip", "bugfix", "in_progress", rule_id="F401", line=5),
                _p("done", "bugfix", "delivered", rule_id="F811", line=6)])
    result = store.replace_for_categories({"bugfix"}, [
        _p("dup-wip", "bugfix", "proposed", rule_id="F401", line=5),    # same key as in_progress
        _p("dup-done", "bugfix", "proposed", rule_id="F811", line=6),   # same key as delivered
        _p("truly-new", "bugfix", "proposed", rule_id="E501", line=9),
    ])
    ids = {p.id: p.status for p in result}
    assert ids.get("wip") == "in_progress" and ids.get("done") == "delivered"   # non-proposed kept
    assert "dup-wip" not in ids and "dup-done" not in ids                        # duplicates suppressed
    assert ids.get("truly-new") == "proposed"


def _sp(pid, area, cat="ux", status="proposed", title=None):
    return Proposal(id=pid, category=cat, area=area, title=title or f"t{pid}", rationale="r",
                    planned_change="c", tier="subjective", source={"area": area}, est_risk="med", status=status)


def test_replace_area_scopes_to_that_area_and_keeps_non_proposed(tmp_path):
    store = ProposalStore(str(tmp_path))
    store.save([_sp("otherarea", "pkgB"), _sp("wip", "pkgA", status="in_progress"), _sp("old", "pkgA")])
    result = store.replace_area("pkgA", {"ux"}, [_sp("new", "pkgA")])
    ids = {p.id: p.status for p in result}
    assert "old" not in ids                        # stale proposed for pkgA dropped
    assert ids.get("wip") == "in_progress"         # non-proposed kept
    assert "otherarea" in ids                      # a different area untouched
    assert ids.get("new") == "proposed"


def test_set_status(tmp_path):
    store = ProposalStore(str(tmp_path))
    store.save([_p("1")])
    store.set_status("1", "dismissed")
    assert store.load()[0].status == "dismissed"


def test_replace_area_dedups_near_duplicate_and_cross_category(tmp_path):
    # #1: the same idea proposed under two categories (ui vs design) collapses, and a re-worded near-dup
    # of an already-present proposal (any status) is suppressed — the main source of board redundancy.
    store = ProposalStore(str(tmp_path))
    store.save([_sp("kept", "src", cat="design", status="delivered",
                    title="Replace fragile regex parsing with a standard markdown parser")])
    fresh = [
        _sp("f1", "src", cat="improvement", title="Replace fragile regex parsing with a dedicated markdown parser"),
        _sp("f2", "src", cat="ux", title="Replace hardcoded hex colors with Tailwind design tokens"),
        _sp("f3", "src", cat="design", title="Replace hardcoded hex colors with Tailwind design tokens"),
    ]
    result = store.replace_area("src", {"ui", "ux", "design", "improvement"}, fresh)
    titles = [p.title for p in result]
    # f1 is a re-worded near-dup of the kept markdown-parser idea → dropped
    assert sum("markdown parser" in t for t in titles) == 1
    # f2/f3 are the SAME idea under two categories → only one survives
    assert sum("hex colors" in t for t in titles) == 1
    assert len(result) == 2                                # kept + one distinct fresh


def test_replace_area_leaves_another_repositorys_proposals_alone(tmp_path):
    """`part` is already in the id and in the scanner dedup key because two parts of a solution
    routinely share a folder name. It was missing here, so a refill of `web`'s `src` deleted the
    agent-filed item for `api`'s `src` — the user's own work item silently gone from the board."""
    store = ProposalStore(str(tmp_path))
    store.save([
        Proposal(id="a", category="improvement", area="src", title="api thing", rationale="r",
                 planned_change="c", tier="subjective", source={}, est_risk="med",
                 status="proposed", part="api"),
        Proposal(id="w", category="improvement", area="src", title="old web thing", rationale="r",
                 planned_change="c", tier="subjective", source={}, est_risk="med",
                 status="proposed", part="web"),
    ])
    fresh = [Proposal(id="w2", category="improvement", area="src", title="new web thing",
                      rationale="r", planned_change="c", tier="subjective", source={},
                      est_risk="med", status="proposed", part="web")]
    store.replace_area("src", {"improvement"}, fresh, visual=False, part="web")

    got = {p.title: p.part for p in store.load()}
    assert got == {"api thing": "api", "new web thing": "web"}


def test_replace_area_without_a_part_behaves_as_it_always_did(tmp_path):
    store = ProposalStore(str(tmp_path))
    store.save([Proposal(id="a", category="improvement", area="src", title="old", rationale="r",
                         planned_change="c", tier="subjective", source={}, est_risk="med",
                         status="proposed", part="")])
    store.replace_area("src", {"improvement"}, [], visual=False)
    assert store.load() == []

def _keyless(pid, cat="boundary", status="proposed", **evidence):
    """A proposal whose `source` carries free-form evidence instead of tool/rule_id/file/line —
    the shape every non-scanner producer builds (boundary split/merge, and anything future)."""
    return Proposal(id=pid, category=cat, area="src", title=f"t{pid}", rationale="r",
                    planned_change="c", tier="advisory", source=dict(evidence),
                    est_risk="med", status=status)


def test_replace_for_categories_keeps_a_different_keyless_proposal(tmp_path):
    # Dismissing ONE proposal whose source has none of tool/rule_id/file/line must not silence every
    # other proposal in that category — they are not the same finding just because they share a shape.
    store = ProposalStore(str(tmp_path))
    store.save([_keyless("split-a", status="dismissed", component="a", splits=3)])
    result = store.replace_for_categories({"boundary"}, [
        _keyless("split-b", component="b", splits=4),
    ])
    ids = {p.id: p.status for p in result}
    assert ids.get("split-b") == "proposed"          # a different finding still reaches the board
    assert ids.get("split-a") == "dismissed"


def test_replace_for_categories_still_suppresses_the_same_keyless_proposal(tmp_path):
    # …while the dedup it exists for still holds: re-reporting the dismissed finding itself stays quiet.
    store = ProposalStore(str(tmp_path))
    store.save([_keyless("split-a", status="dismissed", component="a", splits=3)])
    result = store.replace_for_categories({"boundary"}, [
        _keyless("split-a", component="a", splits=3),
    ])
    assert {p.id: p.status for p in result} == {"split-a": "dismissed"}


def test_replace_for_categories_survives_a_ledger_entry_with_no_source(tmp_path):
    # A row written without `source` deserialises to None; a scan must not crash on it.
    store = ProposalStore(str(tmp_path))
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text('{"proposals": [{"id": "old", "category": "bugfix", "status": "dismissed"}]}',
                          encoding="utf-8")
    result = store.replace_for_categories({"bugfix"}, [_p("new", "bugfix")])
    assert {p.id for p in result} == {"old", "new"}
