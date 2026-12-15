from pathlib import Path
from glyph.knowledge.requirements import (LedgerStore, Ledger, quote_in, normalise, area_id,
                                          open_questions, ledger_complete, Decision)


def test_ids_are_allocated_by_code_and_never_reused(tmp_path):
    st = LedgerStore(str(tmp_path))
    a = st.add("s1", [{"area": "Codex", "text": "plays sounds", "kind": "feature",
                       "source": "message", "quote": "høre lyde"}])
    b = st.add("s1", [{"area": "Codex", "text": "music", "kind": "feature",
                       "source": "interview"}])
    assert [r.id for r in a + b] == ["R1", "R2"]
    st.drop("s1", "R2", "not wanted")
    c = st.add("s1", [{"area": "Units", "text": "tanks", "kind": "feature", "source": "interview"}])
    assert c[0].id == "R3"                                   # R2 is dropped, never reused
    led = st.load("s1")
    assert [r.status for r in led.requirements] == ["active", "dropped", "active"]
    assert {a.id for a in led.areas} == {"codex", "units"}  # areas created on demand


def test_add_is_idempotent_on_the_same_active_requirement(tmp_path):
    st = LedgerStore(str(tmp_path))
    a = st.add("s1", [{"area": "Codex", "text": "plays sounds", "kind": "feature",
                       "source": "message", "quote": "q1"}])
    b = st.add("s1", [{"area": "Codex", "text": "plays sounds", "kind": "feature",
                       "source": "interview", "quote": "q2"}])
    assert [r.id for r in a] == ["R1"]
    assert b == []                                             # nothing new was added
    led = st.load("s1")
    assert len(led.requirements) == 1 and led.requirements[0].id == "R1"


def test_add_is_idempotent_across_whitespace_and_case(tmp_path):
    st = LedgerStore(str(tmp_path))
    st.add("s1", [{"area": "Codex", "text": "Plays  Sounds", "kind": "feature"}])
    again = st.add("s1", [{"area": "Codex", "text": "plays sounds", "kind": "feature"}])
    assert again == []
    assert len(st.load("s1").requirements) == 1


def test_same_text_in_a_different_area_is_a_separate_requirement(tmp_path):
    st = LedgerStore(str(tmp_path))
    st.add("s1", [{"area": "Codex", "text": "plays sounds", "kind": "feature"}])
    again = st.add("s1", [{"area": "Music", "text": "plays sounds", "kind": "feature"}])
    assert len(again) == 1
    assert len(st.load("s1").requirements) == 2


def test_readding_a_dropped_requirements_text_adds_it_again(tmp_path):
    st = LedgerStore(str(tmp_path))
    r = st.add("s1", [{"area": "Codex", "text": "plays sounds", "kind": "feature"}])
    st.drop("s1", r[0].id, "not wanted")
    again = st.add("s1", [{"area": "Codex", "text": "plays sounds", "kind": "feature"}])
    assert len(again) == 1
    led = st.load("s1")
    assert [req.status for req in led.requirements] == ["dropped", "active"]


def test_round_trip_and_markdown(tmp_path):
    st = LedgerStore(str(tmp_path))
    st.add("s1", [{"area": "Grafik", "text": "AAA look", "kind": "quality", "source": "message",
                   "quote": "bedste AAA stil"}])
    led = st.load("s1")
    assert led.requirements[0].quote == "bedste AAA stil"
    md = st.path("s1").with_suffix(".md").read_text(encoding="utf-8")
    assert "R1" in md and "AAA look" in md and "bedste AAA stil" in md


def test_missing_file_is_an_empty_ledger(tmp_path):
    st = LedgerStore(str(tmp_path))
    assert not st.exists("nope")
    assert st.load("nope").requirements == []


def test_quote_check_normalises_whitespace_and_case():
    msgs = ["Man skal kunne høre lyde\nder er tilknyttet dem.", "Anden besked"]
    assert quote_in("man skal kunne høre lyde der er tilknyttet dem", msgs)
    assert not quote_in("Man skal kunne se video", msgs)
    assert not quote_in("", msgs)
    # a quote spanning two messages is not in either one
    assert not quote_in("tilknyttet dem. Anden besked", msgs)


def test_area_id_is_a_slug():
    assert area_id("Terræn og grafik!") == "terræn-og-grafik"
    assert normalise("  A\n\tB  ") == "a b"


def test_complete_needs_every_area_settled_and_confirmation():
    led = Ledger()
    from glyph.knowledge.requirements import Area
    led.areas = [Area(id="units", name="Units", status="settled"),
                 Area(id="codex", name="Codex", status="open")]
    assert not ledger_complete(led)
    led.areas[1].status = "settled"
    assert not ledger_complete(led)               # not yet confirmed by the person
    led.confirmed = True
    assert ledger_complete(led)


def test_open_questions_are_decisions_without_an_answer():
    led = Ledger(decisions=[Decision(area="units", question="q1", options=["a"], recommended="a",
                                     answer="", took_recommendation=False, by=""),
                            Decision(area="units", question="q2", options=["a"], recommended="a",
                                     answer="a", took_recommendation=True, by="user")])
    assert [d.question for d in open_questions(led, "units")] == ["q1"]


def test_corrupt_json_text_is_quarantined(tmp_path):
    st = LedgerStore(str(tmp_path))
    corrupt_text = "{ broken"
    st.path("s1").parent.mkdir(parents=True, exist_ok=True)
    st.path("s1").write_text(corrupt_text, encoding="utf-8")
    # load returns empty ledger
    led = st.load("s1")
    assert led.requirements == []
    # original file is gone
    assert not st.path("s1").is_file()
    # quarantined file exists with original content
    import glob
    corrupts = glob.glob(str(st.path("s1")).replace(".json", ".json.corrupt-*"))
    assert len(corrupts) == 1
    assert corrupts[0].endswith(".corrupt-" + str(int(corrupts[0].split("-")[-1])))
    assert Path(corrupts[0]).read_text(encoding="utf-8") == corrupt_text


def test_non_dict_json_is_quarantined(tmp_path):
    from pathlib import Path
    st = LedgerStore(str(tmp_path))
    json_text = "[1, 2]"
    st.path("s1").parent.mkdir(parents=True, exist_ok=True)
    st.path("s1").write_text(json_text, encoding="utf-8")
    # load returns empty ledger
    led = st.load("s1")
    assert led.requirements == []
    # original file is gone
    assert not st.path("s1").is_file()
    # quarantined file exists
    import glob
    corrupts = glob.glob(str(st.path("s1")).replace(".json", ".json.corrupt-*"))
    assert len(corrupts) == 1
    assert Path(corrupts[0]).read_text(encoding="utf-8") == json_text


def test_missing_file_creates_no_corrupt_marker(tmp_path):
    st = LedgerStore(str(tmp_path))
    # load missing file returns empty ledger
    led = st.load("nope")
    assert led.requirements == []
    # no corrupt file is created
    import glob
    corrupts = glob.glob(str(st.path("nope")).replace(".json", ".json.corrupt-*"))
    assert len(corrupts) == 0


def test_after_corrupt_load_add_starts_at_r1(tmp_path):
    st = LedgerStore(str(tmp_path))
    corrupt_text = "{ broken"
    st.path("s1").parent.mkdir(parents=True, exist_ok=True)
    st.path("s1").write_text(corrupt_text, encoding="utf-8")
    # load corrupted file
    led = st.load("s1")
    assert led.requirements == []
    # add a new requirement - should start at R1
    reqs = st.add("s1", [{"area": "Test", "text": "test item", "kind": "feature", "source": "interview"}])
    assert reqs[0].id == "R1"
    # quarantined file is still there
    import glob
    corrupts = glob.glob(str(st.path("s1")).replace(".json", ".json.corrupt-*"))
    assert len(corrupts) == 1


def test_multiple_corrupt_loads_within_same_second_preserve_both(tmp_path, monkeypatch):
    import glyph.knowledge.requirements as req_module
    st = LedgerStore(str(tmp_path))
    # Monkeypatch time.time to return a constant
    monkeypatch.setattr(req_module.time, "time", lambda: 1000.0)

    # First corrupt file
    st.path("s1").parent.mkdir(parents=True, exist_ok=True)
    corrupt_text_1 = "{ broken first"
    st.path("s1").write_text(corrupt_text_1, encoding="utf-8")
    led1 = st.load("s1")
    assert led1.requirements == []

    # Verify first quarantine file exists
    import glob
    corrupts = glob.glob(str(st.path("s1")).replace(".json", ".json.corrupt-*"))
    assert len(corrupts) == 1
    corrupt_path_1 = Path(corrupts[0])
    assert corrupt_path_1.read_text(encoding="utf-8") == corrupt_text_1

    # Second corrupt file with different content (same second)
    corrupt_text_2 = "{ broken second"
    st.path("s1").write_text(corrupt_text_2, encoding="utf-8")
    led2 = st.load("s1")
    assert led2.requirements == []

    # Verify both quarantine files exist with their own content
    corrupts = glob.glob(str(st.path("s1")).replace(".json", ".json.corrupt-*"))
    assert len(corrupts) == 2
    contents = {Path(c).read_text(encoding="utf-8") for c in corrupts}
    assert corrupt_text_1 in contents
    assert corrupt_text_2 in contents
