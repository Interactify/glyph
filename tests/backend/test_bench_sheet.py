"""The blind sheet, the unblinding, and the reproducibility check."""
import csv
import json
import re
from pathlib import Path

import pytest

from glyph.bench.sheet import make_sheet, unblind

DOC = """# Bench

## How to run it

```text
p
```

## Scoring sheet

- a point per fact.

## Results

| Date | Model | Score |
|---|---|---|
| 2026-09-24 | SECRET-MODEL-NAME | 5.5 |
"""


def _bench_files(tmp_path, sections='["Scoring sheet"]'):
    (tmp_path / "b.md").write_text(DOC)
    t = tmp_path / "b.toml"
    t.write_text('id = "b1"\ntitle = "Bench"\nsource = "repo"\nprompt = "p"\nclarify_answer = "c"\n'
                 f'sheet_file = "b.md"\nsheet_sections = {sections}\n')
    return t


def _out(tmp_path, conds=("master", "feat-x"), n=3, calibrate=False, name="out", answers=None):
    toml = _bench_files(tmp_path)
    out = tmp_path / name
    out.mkdir()
    records = []
    k = 0
    for i in range(n):
        for c in conds:
            k += 1
            work = str(out / "work" / f"{k:08x}")
            answer = (answers or {}).get((c, i), f"Answer text number {k}. See {work}/src/app.js:12 "
                                                 f"and {work}.")
            records.append({
                "run_id": f"run{k:04d}abcd", "benchmark": "b1", "condition": c, "index": i,
                "code_condition": c, "session_id": f"sess{k:04d}ffff", "project_id": f"proj{k:04d}",
                "work_root": work, "work_root_real": work, "scratch_root": str(out / "scratch" / f"{k:08x}"),
                "started_at": f"2026-09-25T10:{k:02d}:00+00:00", "status": "done",
                "timed_out": k == 2, "answer": answer, "answer_role": "assistant",
                "answer_pick": "longest", "answer_candidates": [], "prompts": [],
                "turns": 10 + k, "calls": 20 + k, "sub_agents": 0, "duration_s": 60.0 * k,
                "code_commit": "abc", "code_dirty": False,
                "model_summary": {"model": "glm-x", "servers": ["primary"]}, "parts": []})
    (out / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    (out / "benchmark.json").write_text(json.dumps({
        "id": "b1", "title": "Bench", "path": str(toml), "calibrate": calibrate, "n": n,
        "conditions": [{"name": c, "code": f"/code/wt-{c}", "from": c} for c in conds]}))
    return out, records


def _labels(sheet: str) -> list[str]:
    return re.findall(r"^## (Answer \d+)$", sheet, flags=re.M)


def _score(out, scores: dict):
    """Fill scores.csv: `scores` maps (condition, index) → score; a duplicate gets its original's
    score plus `dup_delta` when given as {(c, i): (score, dup_delta)}."""
    key = json.loads((out / "key.json").read_text())["labels"]
    rows = []
    for label, k in key.items():
        orig = k["duplicate_of"]
        s = scores[(k["condition"], k["index"])]
        base, delta = s if isinstance(s, tuple) else (s, 0)
        rows.append({"label": label, "score": base + (delta if orig else 0),
                     "false_claims": 1 if k["condition"] == "master" else 0,
                     "beyond_rubric": 0.5, "notes": ""})
    with open(out / "sheet" / "scores.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["label", "score", "false_claims", "beyond_rubric", "notes"])
        w.writeheader()
        w.writerows(rows)
    return out / "sheet" / "scores.csv"


# ---- the sheet -----------------------------------------------------------------------------------

def test_the_sheet_leaks_no_condition_or_run_identity(tmp_path):
    out, records = _out(tmp_path)
    before = (out / "runs.jsonl").read_bytes()
    make_sheet(out, seed=7)
    sheet = (out / "sheet" / "sheet.md").read_text()
    for r in records:
        for leak in (r["run_id"], r["session_id"], r["project_id"], r["started_at"],
                     r["work_root"], r["scratch_root"], r["condition"]):
            assert leak not in sheet, leak
        assert r["answer"].split(".")[0] in sheet
    assert "<project>/src/app.js:12" in sheet
    assert not re.search(r"\d{4}-\d\d-\d\dT\d\d:\d\d", sheet), "no timestamp"
    for word in ("timed out", "timed_out", "duration", "turns", "status"):
        assert word not in sheet.lower()
    assert (out / "runs.jsonl").read_bytes() == before, "runs.jsonl is read, never written"


def test_the_same_seed_gives_the_same_sheet_and_another_seed_a_different_order(tmp_path):
    a, _ = _out(tmp_path, name="a")
    b, _ = _out(tmp_path, name="b")
    c, _ = _out(tmp_path, name="c")
    make_sheet(a, seed=1)
    make_sheet(b, seed=1)
    make_sheet(c, seed=2)

    def order(out):
        key = json.loads((out / "key.json").read_text())["labels"]
        return [(k["condition"], k["index"], k["duplicate_of"]) for k in key.values()]
    assert order(a) == order(b)
    assert order(a) != order(c)
    assert json.loads((a / "key.json").read_text())["seed"] == 1


def test_a_sheet_without_a_seed_keeps_the_one_it_drew(tmp_path):
    out, _ = _out(tmp_path)
    make_sheet(out)
    assert isinstance(json.loads((out / "key.json").read_text())["seed"], int)


def test_repeats_appear_under_new_labels_and_the_key_links_them(tmp_path):
    out, records = _out(tmp_path)
    make_sheet(out, seed=3, repeats=2)
    sheet = (out / "sheet" / "sheet.md").read_text()
    labels = _labels(sheet)
    assert labels == [f"Answer {i:02d}" for i in range(1, len(records) + 3)]
    key = json.loads((out / "key.json").read_text())
    assert list(key.keys())[0] == "_" and "do not open" in key["_"].lower()
    dups = {lbl: k for lbl, k in key["labels"].items() if k["duplicate_of"]}
    assert len(dups) == 2
    for lbl, k in dups.items():
        orig = key["labels"][k["duplicate_of"]]
        assert (orig["run_id"], orig["duplicate_of"]) == (k["run_id"], None)
        text = lambda l: sheet.split(f"## {l}\n", 1)[1].split("\n## Answer ", 1)[0]
        assert text(lbl) == text(k["duplicate_of"])
    header = (out / "sheet" / "scores.csv").read_text().splitlines()
    assert header[0] == "label,score,false_claims,beyond_rubric,notes"
    assert [ln.split(",")[0] for ln in header[1:]] == labels


def test_results_section_never_reaches_the_sheet(tmp_path):
    out, _ = _out(tmp_path)
    make_sheet(out, seed=1)
    sheet = (out / "sheet" / "sheet.md").read_text()
    assert "a point per fact" in sheet
    assert "SECRET-MODEL-NAME" not in sheet and "## Results" not in sheet
    # a definition edited afterwards to list Results is refused, not obeyed
    _bench_files(tmp_path, sections='["Scoring sheet", "Results"]')
    (out / "key.json").unlink()
    with pytest.raises(Exception, match="Results"):
        make_sheet(out, seed=1)


def test_an_existing_sheet_is_not_overwritten(tmp_path):
    out, _ = _out(tmp_path)
    make_sheet(out, seed=1)
    with pytest.raises(FileExistsError):
        make_sheet(out, seed=2)


# ---- unblinding ----------------------------------------------------------------------------------

def test_unblind_ranges_means_and_consistency(tmp_path):
    out, _ = _out(tmp_path)
    make_sheet(out, seed=5, repeats=2)
    before = (out / "runs.jsonl").read_bytes()
    # every duplicate is scored 1.0 higher than its original, whichever two the seed picks
    scores = {("master", 0): (5.5, 1.0), ("master", 1): (3.5, 1.0), ("master", 2): (4.0, 1.0),
              ("feat-x", 0): (6.0, 1.0), ("feat-x", 1): (7.0, 1.0), ("feat-x", 2): (8.0, 1.0)}
    report = unblind(out, _score(out, scores))
    assert (out / "report.md").read_text() == report
    assert "| master | 5.5, 3.5, 4.0 | 4.33 | 3.5–5.5 | 3 |" in report
    assert "| feat-x | 6.0, 7.0, 8.0 | 7.00 | 6.0–8.0 | 0 |" in report
    # durations: master runs are k=1,3,5 → 60,180,300 s → 3.0 min; turns 11,13,15 → 13.0
    assert "| master | 3.0 min | 13.0 | 23.0 | 0 |" in report
    assert "| feat-x | 4.0 min | 14.0 | 24.0 | 1 |" in report   # k=2 timed out
    assert re.search(r"largest difference: 1\.0", report)
    assert (out / "runs.jsonl").read_bytes() == before


def test_unblind_refuses_an_unscored_label(tmp_path):
    out, _ = _out(tmp_path)
    make_sheet(out, seed=5)
    csv_path = out / "sheet" / "scores.csv"
    with pytest.raises(ValueError, match="Answer"):
        unblind(out, csv_path)


def test_the_reading_rule_calls_a_difference_inside_the_calibration_spread_no_result(tmp_path):
    cal, _ = _out(tmp_path, conds=("A", "A′"), calibrate=True, name="cal")
    make_sheet(cal, seed=1)
    cal_report = unblind(cal, _score(cal, {("A", 0): 4.0, ("A", 1): 5.0, ("A", 2): 6.0,
                                           ("A′", 0): 3.0, ("A′", 1): 4.0, ("A′", 2): 5.0}))
    assert "A/A difference of means: 1.00" in cal_report
    assert "A: 4.0–6.0" in cal_report and "A′: 3.0–5.0" in cal_report

    # 0.83 apart, ranges NOT overlapping, but smaller than the A/A difference → no result
    out, _ = _out(tmp_path, name="cmp")
    make_sheet(out, seed=1)
    report = unblind(out, _score(out, {("master", 0): 4.0, ("master", 1): 4.2, ("master", 2): 4.3,
                                       ("feat-x", 0): 5.0, ("feat-x", 1): 5.0, ("feat-x", 2): 5.0}),
                     calibration=cal)
    assert "Between two conditions, a difference of means smaller than the A/A difference, or " \
           "with overlapping ranges, is not a result." in report
    line = next(ln for ln in report.splitlines() if ln.startswith("| feat-x vs master")
                or ln.startswith("| master vs feat-x"))
    assert "not a result" in line and "smaller than the A/A difference" in line

    # overlapping ranges → no result, whatever the difference
    out2, _ = _out(tmp_path, name="cmp2")
    make_sheet(out2, seed=1)
    report2 = unblind(out2, _score(out2, {("master", 0): 2.0, ("master", 1): 3.0, ("master", 2): 9.0,
                                          ("feat-x", 0): 6.0, ("feat-x", 1): 7.0, ("feat-x", 2): 8.0}),
                      calibration=cal)
    line2 = next(ln for ln in report2.splitlines() if " vs " in ln and ln.startswith("| "))
    assert "not a result" in line2 and "overlap" in line2


def test_no_calibration_is_said_not_implied(tmp_path):
    out, _ = _out(tmp_path)
    make_sheet(out, seed=1)
    report = unblind(out, _score(out, {("master", 0): 1.0, ("master", 1): 1.0, ("master", 2): 1.0,
                                       ("feat-x", 0): 9.0, ("feat-x", 1): 9.0, ("feat-x", 2): 9.0}))
    assert "No calibration exists for this model and benchmark" in report
    assert "cannot be judged" in report
    line = next(ln for ln in report.splitlines() if " vs " in ln and ln.startswith("| "))
    assert "cannot be judged" in line and "a result" not in line.replace("not a result", "")


def test_a_calibration_of_another_model_is_not_used(tmp_path):
    cal, recs = _out(tmp_path, conds=("A", "A′"), calibrate=True, name="cal")
    lines = [json.loads(x) for x in (cal / "runs.jsonl").read_text().splitlines()]
    for r in lines:
        r["model_summary"] = {"model": "another-model", "servers": ["primary"]}
    (cal / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lines))
    make_sheet(cal, seed=1)
    _score(cal, {(c, i): 5.0 for c in ("A", "A′") for i in range(3)})
    out, _ = _out(tmp_path, name="cmp")
    make_sheet(out, seed=1)
    report = unblind(out, _score(out, {(c, i): 5.0 for c in ("master", "feat-x") for i in range(3)}),
                     calibration=cal)
    assert "No calibration exists for this model and benchmark" in report
    assert "another-model" in report


def test_a_suggested_results_row_is_offered_not_written(tmp_path):
    out, _ = _out(tmp_path)
    make_sheet(out, seed=1)
    report = unblind(out, _score(out, {(c, i): 5.0 for c in ("master", "feat-x") for i in range(3)}))
    assert "| 2026-09-25 | glm-x, master |" in report
    assert (tmp_path / "b.md").read_text() == DOC


def test_the_command_line_makes_the_sheet_and_unblinds(tmp_path, capsys):
    from glyph.bench import __main__ as cli
    cal, _ = _out(tmp_path, conds=("A", "A′"), calibrate=True, name="cal")
    assert cli.main(["sheet", str(cal), "--seed", "4"]) == 0
    assert cli.main(["sheet", str(cal)]) == 2, "an existing sheet is kept"
    _score(cal, {(c, i): 5.0 + i for c in ("A", "A′") for i in range(3)})
    assert cli.main(["unblind", str(cal)]) == 0
    out, _ = _out(tmp_path, name="cmp")
    assert cli.main(["sheet", str(out)]) == 0
    scores = _score(out, {(c, i): 5.0 for c in ("master", "feat-x") for i in range(3)})
    capsys.readouterr()
    assert cli.main(["unblind", str(out), "--scores", str(scores), "--calibration", str(cal)]) == 0
    said = capsys.readouterr().out
    assert "A/A difference of means: 0.00" in said
    assert (out / "report.md").is_file()


# ---- the review's minors ---------------------------------------------------------------------------

def test_the_code_path_of_a_condition_never_reaches_the_sheet(tmp_path):
    """The agent can see its checkout's path (a refusal of the shell's own-source guard quotes it);
    it names the condition, so the sheet redacts it (review M3)."""
    answers = {("feat-x", 1): "Refused: /code/wt-feat-x/backend/glyph/tools/shell.py guards it."}
    out, _ = _out(tmp_path, answers=answers)
    make_sheet(out, seed=1)
    sheet = (out / "sheet" / "sheet.md").read_text()
    assert "wt-feat-x" not in sheet and "/code/" not in sheet
    assert "<glyph>/backend/glyph/tools/shell.py" in sheet


def test_the_scorer_gets_a_folder_with_only_the_sheet_and_the_scores(tmp_path):
    """`runs.jsonl` beside the sheet unblinds as well as the key does (review M4)."""
    out, _ = _out(tmp_path)
    make_sheet(out, seed=1)
    assert sorted(p.name for p in (out / "sheet").iterdir()) == ["scores.csv", "sheet.md"]
    head = (out / "sheet" / "sheet.md").read_text().split("## Scoring sheet")[0]
    for name in ("key.json", "runs.jsonl", "benchmark.json", "report.md", "scratch/", "work/"):
        assert name in head
    assert not (out / "sheet.md").exists()


def test_a_difference_inside_the_scorers_own_noise_or_equal_to_the_aa_is_no_result(tmp_path):
    """The verdict counted the A/A spread and range overlap, but not the scorer's own
    inconsistency the same report calls noise — and read a tie with the A/A as "exceeds" (M5)."""
    cal, _ = _out(tmp_path, conds=("A", "A′"), calibrate=True, name="cal")
    make_sheet(cal, seed=1)
    _score(cal, {("A", 0): 4.0, ("A", 1): 4.5, ("A", 2): 5.0,
                 ("A′", 0): 3.5, ("A′", 1): 4.0, ("A′", 2): 4.5})           # A/A = 0.50
    # 1.0 apart, ranges apart, but the scorer disagreed with themself by 1.5
    out, _ = _out(tmp_path, name="noisy")
    make_sheet(out, seed=1, repeats=2)
    report = unblind(out, _score(out, {("master", 0): (4.0, 1.5), ("master", 1): (4.0, 1.5),
                                       ("master", 2): (4.0, 1.5), ("feat-x", 0): (5.0, 1.5),
                                       ("feat-x", 1): (5.0, 1.5), ("feat-x", 2): (5.0, 1.5)}),
                     calibration=cal)
    line = next(ln for ln in report.splitlines() if " vs " in ln and ln.startswith("| "))
    assert "not a result" in line and "scorer" in line, line
    # exactly the A/A difference is not beyond it
    out2, _ = _out(tmp_path, name="tie")
    make_sheet(out2, seed=1, repeats=0)
    report2 = unblind(out2, _score(out2, {("master", 0): 4.0, ("master", 1): 4.0, ("master", 2): 4.0,
                                          ("feat-x", 0): 4.5, ("feat-x", 1): 4.5, ("feat-x", 2): 4.5}),
                      calibration=cal)
    line2 = next(ln for ln in report2.splitlines() if " vs " in ln and ln.startswith("| "))
    assert "not a result" in line2 and "A/A" in line2, line2
