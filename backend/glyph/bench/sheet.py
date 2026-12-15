"""The blind sheet, the unblinding, and the reproducibility check.

`make_sheet` turns `runs.jsonl` into three files. The two the scorer gets are in `sheet/`, alone:
`runs.jsonl`, `benchmark.json` and the scratch directories beside them unblind as well as the key.

* `sheet/sheet.md` — the benchmark's scoring sections verbatim, then every answer, shuffled, under a
  neutral label. `repeats` answers appear a second time under their own new labels, so the
  scorer's own consistency is measured. Every run's work root reads `<project>/`. Nothing that
  identifies a run is in it: no condition, run or session id, time, turn or call count, or outcome.
  A timed-out run's answer is there as it is — blind means blind.
* `key.json` — which label is which run. The scorer does not open it.
* `sheet/scores.csv` — the template the scorer fills.

`unblind` joins the scores with the key and says what they show — and, as importantly, what they
do not: a difference inside the A/A spread of identical code is not a result, and without a
calibration no difference can be judged at all.
"""
from __future__ import annotations

import csv
import json
import os
import random
import secrets
import statistics
from datetime import date
from pathlib import Path

from glyph.bench.definition import load
from glyph.bench.run import RunError, read_records

SCORE_COLUMNS = ["label", "score", "false_claims", "beyond_rubric", "notes"]
KEY_WARNING = ("DO NOT OPEN until every score is written in scores.csv — this file says which "
               "answer came from which run.")
READING_RULE = ("Between two conditions, a difference of means smaller than the A/A difference, "
                "or with overlapping ranges, is not a result.")
PROJECT = "<project>"
GLYPH = "<glyph>"
#: The folder handed to the scorer: the sheet and the scores template, nothing else.
SHEET_DIR = "sheet"


def sheet_dir(out: Path) -> Path:
    return Path(out) / SHEET_DIR


# ---- the sheet -----------------------------------------------------------------------------------

def _meta(out: Path) -> dict:
    path = out / "benchmark.json"
    if not path.is_file():
        raise RunError(f"{out} has no benchmark.json — not a benchmark run directory")
    return json.loads(path.read_text())


def _variants(path: str) -> list[str]:
    """A path as an answer may spell it (macOS /tmp and /var are /private/…)."""
    out = {path}
    if path.startswith("/private/"):
        out.add(path[len("/private"):])
    elif path.startswith(("/tmp/", "/var/")):
        out.add("/private" + path)
    return sorted(out, key=len, reverse=True)


def blind_text(rec: dict, code_paths: list[str] = ()) -> str:
    """The answer with every path that names this run's directories — or ANY condition's checkout,
    which the agent can see and which names its condition — replaced by a placeholder, and every
    id the runner gave it removed."""
    text = str(rec.get("answer") or "")
    roots = [(str(rec.get(k) or ""), ph) for k, ph in (("work_root_real", PROJECT),
                                                        ("work_root", PROJECT),
                                                        ("scratch_root", GLYPH))]
    for code in code_paths:
        roots += [(code, GLYPH), (os.path.realpath(code), GLYPH)]
    # longest first: a checkout path must not be half-replaced by a shorter one inside it
    variants = sorted({(v, ph) for root, ph in roots if root for v in _variants(root)},
                      key=lambda t: len(t[0]), reverse=True)
    for v, placeholder in variants:
        text = text.replace(v + "/", placeholder + "/").replace(v, placeholder)
    for key in ("run_id", "session_id", "project_id"):
        ident = str(rec.get(key) or "")
        if len(ident) >= 6:
            text = text.replace(ident, "<id>")
    return text


def make_sheet(out: Path, *, seed: int | None = None, repeats: int = 2, force: bool = False) -> None:
    out = Path(out)
    records = read_records(out)
    if not records:
        raise RunError(f"{out}/runs.jsonl holds no runs")
    if (out / "key.json").exists() and not force:
        raise FileExistsError(f"{out}/key.json exists: a sheet was made and its scores are keyed to "
                              f"it. Remove key.json and {SHEET_DIR}/ to make a new one.")
    meta = _meta(out)
    if not meta.get("path"):
        raise RunError("benchmark.json names no benchmark file")
    bench = load(meta["path"])                   # refuses a definition that lists Results
    code_paths = [str(c.get("code")) for c in meta.get("conditions") or [] if c.get("code")]
    if seed is None:
        seed = secrets.randbits(32)
    rng = random.Random(seed)
    order = list(range(len(records)))
    rng.shuffle(order)
    again = rng.sample(order, min(max(0, repeats), len(order)))
    entries = [(i, False) for i in order] + [(i, True) for i in again]
    rng.shuffle(entries)
    # A repeat is always the SECOND time a run appears, whatever order the shuffle gave.
    labels: dict[str, dict] = {}
    first: dict[int, str] = {}
    body = []
    for n, (i, _) in enumerate(entries, start=1):
        label = f"Answer {n:02d}"
        rec = records[i]
        labels[label] = {"run_id": rec.get("run_id"), "condition": rec.get("condition"),
                         "index": rec.get("index"), "duplicate_of": first.get(i)}
        first.setdefault(i, label)
        text = blind_text(rec, code_paths).strip() or "(no answer was left)"
        body.append(f"## {label}\n\n{text}\n")
    head = (f"# Blind sheet: {bench.title}\n\n"
            "Score every answer below with the sheet that follows. The answers are in random "
            "order, and some appear twice under different labels: score each one on its own. "
            "Paths inside the project read `<project>/`, and Glyph's own `<glyph>/`. Write your "
            "scores into scores.csv beside this file. Until every score is written, open nothing "
            "else in the run directory: key.json, runs.jsonl, benchmark.json, report.md, scratch/ "
            "and work/ each say which answer came from which run.\n\n")
    sheet = head + bench.sheet_text().rstrip() + "\n\n---\n\n" + "\n---\n\n".join(body)
    sheet_dir(out).mkdir(exist_ok=True)
    (sheet_dir(out) / "sheet.md").write_text(sheet)
    (out / "key.json").write_text(json.dumps({"_": KEY_WARNING, "seed": seed, "labels": labels},
                                             indent=2, ensure_ascii=False) + "\n")
    with open(sheet_dir(out) / "scores.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(SCORE_COLUMNS)
        for label in labels:
            w.writerow([label, "", "", "", ""])


# ---- unblinding ----------------------------------------------------------------------------------

def _num(value: str | None) -> float | None:
    value = (value or "").strip().replace(",", ".") if isinstance(value, str) else value
    if value in ("", None):
        return None
    return float(value)


def _read_scores(path: Path, labels: dict) -> dict[str, dict]:
    with open(path, newline="") as f:
        rows = {r["label"].strip(): r for r in csv.DictReader(f) if (r.get("label") or "").strip()}
    missing = [lbl for lbl in labels if _num(rows.get(lbl, {}).get("score")) is None]
    if missing:
        raise ValueError(f"{path} has no score for: {', '.join(missing)}")
    return {lbl: {"score": _num(rows[lbl]["score"]),
                  "false_claims": _num(rows[lbl].get("false_claims")),
                  "beyond_rubric": _num(rows[lbl].get("beyond_rubric")),
                  "notes": (rows[lbl].get("notes") or "").strip()} for lbl in labels}


def _joined(out: Path, scores_csv: Path) -> tuple[dict, list[dict], dict[str, dict], dict]:
    """(meta, records, per-run scored entries keyed by run_id, key labels)."""
    meta = _meta(out)
    key = json.loads((out / "key.json").read_text())
    labels = key["labels"]
    scores = _read_scores(Path(scores_csv), labels)
    records = read_records(out)
    by_run = {r["run_id"]: r for r in records}
    scored: dict[str, dict] = {}
    for label, k in labels.items():
        if k.get("duplicate_of") is None:
            scored[k["run_id"]] = {**scores[label], "label": label, "record": by_run.get(k["run_id"], {})}
    return meta, records, scored, {lbl: {**k, **scores[lbl]} for lbl, k in labels.items()}


def _fmt(x: float | None, nd: int = 1) -> str:
    return "–" if x is None else f"{x:.{nd}f}"


def _per_condition(meta: dict, records: list[dict], scored: dict) -> dict[str, dict]:
    names = [c["name"] for c in meta.get("conditions") or []]
    for r in records:
        if r["condition"] not in names:
            names.append(r["condition"])
    out = {}
    for name in names:
        runs = sorted((r for r in records if r["condition"] == name), key=lambda r: r["index"])
        runs = [r for r in runs if r["run_id"] in scored]
        if not runs:
            continue
        s = [scored[r["run_id"]]["score"] for r in runs]
        fc = [scored[r["run_id"]]["false_claims"] for r in runs]
        br = [scored[r["run_id"]]["beyond_rubric"] for r in runs]

        def mean(key):
            vals = [r.get(key) for r in runs if isinstance(r.get(key), (int, float))]
            return statistics.fmean(vals) if vals else None
        out[name] = {"scores": s, "mean": statistics.fmean(s), "lo": min(s), "hi": max(s),
                     "false_claims": fc, "beyond": br, "duration": mean("duration_s"),
                     "turns": mean("turns"), "calls": mean("calls"),
                     "timed_out": sum(1 for r in runs if r.get("timed_out")), "runs": runs,
                     "models": sorted({str((r.get("model_summary") or {}).get("model") or "")
                                       for r in runs})}
    return out


def _models(records: list[dict]) -> list[str]:
    return sorted({str((r.get("model_summary") or {}).get("model") or "?") for r in records})


def _calibration(meta: dict, conds: dict, records: list[dict], calibration: Path | None,
                 bench_id: str) -> tuple[dict | None, str]:
    """(A/A figures, why there are none). From this directory when it IS a calibration, else from
    `calibration` when that is one of the same benchmark and model."""
    if meta.get("calibrate"):
        return _aa(conds), ""
    if calibration is None:
        return None, "none was given (unblind … --calibration <dir of a --calibrate run>)"
    cal = Path(calibration)
    try:
        cmeta, crecords, cscored, _ = _joined(cal, sheet_dir(cal) / "scores.csv")
    except (OSError, ValueError, KeyError, RunError) as exc:
        return None, f"{cal} could not be read as a scored calibration: {exc}"
    if not cmeta.get("calibrate"):
        return None, f"{cal} is not a --calibrate run"
    if cmeta.get("id") != bench_id:
        return None, f"{cal} calibrates benchmark {cmeta.get('id')!r}, not {bench_id!r}"
    mine, theirs = _models(records), _models(crecords)
    if mine != theirs:
        return None, (f"{cal} calibrates model {', '.join(theirs)}, not {', '.join(mine)}")
    return _aa(_per_condition(cmeta, crecords, cscored)), ""


def _aa(conds: dict) -> dict | None:
    if len(conds) != 2:
        return None
    (a, x), (b, y) = conds.items()
    return {"a": a, "b": b, "diff": abs(x["mean"] - y["mean"]),
            "range_a": (x["lo"], x["hi"]), "range_b": (y["lo"], y["hi"])}


def _verdict(x: dict, y: dict, aa: dict | None, noise: float | None = None) -> str:
    diff = abs(x["mean"] - y["mean"])
    overlap = x["lo"] <= y["hi"] and y["lo"] <= x["hi"]
    reasons = []
    if aa is not None and diff < aa["diff"]:
        reasons.append(f"smaller than the A/A difference ({aa['diff']:.2f})")
    elif aa is not None and diff <= aa["diff"]:
        reasons.append(f"equal to the A/A difference ({aa['diff']:.2f})")
    if overlap:
        reasons.append("the ranges overlap")
    if noise is not None and diff <= noise:
        reasons.append(f"inside the scorer's own noise (a repeat was scored {noise:.1f} apart)")
    if reasons:
        return "not a result: " + "; ".join(reasons)
    if aa is None:
        return "cannot be judged: no calibration for this model and benchmark"
    return (f"exceeds the calibration spread (A/A {aa['diff']:.2f}) and the ranges do not overlap"
            f" — n={min(len(x['scores']), len(y['scores']))} per condition")


def unblind(out: Path, scores_csv: Path, calibration: Path | None = None) -> str:
    out = Path(out)
    meta, records, scored, labels = _joined(out, scores_csv)
    conds = _per_condition(meta, records, scored)
    aa, why_not = _calibration(meta, conds, records, calibration, meta.get("id"))
    lines = [f"# Unblinded: {meta.get('title') or meta.get('id')}", "",
             f"Benchmark `{meta.get('id')}`; model {', '.join(_models(records))}; "
             f"{len(records)} runs; sheet seed {json.loads((out / 'key.json').read_text()).get('seed')}.",
             "", "## Scores per condition", "",
             "| Condition | Scores (run order) | Mean | Range | False claims | Beyond the rubric |",
             "|---|---|---|---|---|---|"]
    for name, c in conds.items():
        fc = sum(v for v in c["false_claims"] if v is not None)
        br = [v for v in c["beyond"] if v is not None]
        lines.append(f"| {name} | {', '.join(_fmt(s) for s in c['scores'])} | {c['mean']:.2f} | "
                     f"{_fmt(c['lo'])}–{_fmt(c['hi'])} | {fc:g} | "
                     f"{_fmt(statistics.fmean(br)) if br else '–'} |")
    lines += ["", "| Condition | Mean time | Mean turns | Mean calls | Timed out |", "|---|---|---|---|---|"]
    for name, c in conds.items():
        t = None if c["duration"] is None else c["duration"] / 60
        lines.append(f"| {name} | {_fmt(t)} min | {_fmt(c['turns'])} | {_fmt(c['calls'])} | "
                     f"{c['timed_out']} |")

    lines += ["", "## Scorer consistency", ""]
    dups = [(lbl, k) for lbl, k in labels.items() if k.get("duplicate_of")]
    noise = (max(abs(k["score"] - labels[k["duplicate_of"]]["score"]) for _, k in dups)
             if dups else None)
    if dups:
        diffs = []
        for lbl, k in dups:
            d = abs(k["score"] - labels[k["duplicate_of"]]["score"])
            diffs.append(d)
            lines.append(f"- {lbl} repeats {k['duplicate_of']}: |{_fmt(k['score'])} − "
                         f"{_fmt(labels[k['duplicate_of']]['score'])}| = {d:.1f}")
        lines.append(f"- largest difference: {max(diffs):.1f} — a difference between conditions "
                     "no larger than this is inside the scorer's own noise.")
    else:
        lines.append("- no answer was repeated, so the scorer's consistency was not measured.")

    lines += ["", "## Calibration", ""]
    if aa is not None:
        lines += [f"- A/A difference of means: {aa['diff']:.2f} (identical code, run as two blind "
                  "conditions)",
                  f"- {aa['a']}: {_fmt(aa['range_a'][0])}–{_fmt(aa['range_a'][1])}; "
                  f"{aa['b']}: {_fmt(aa['range_b'][0])}–{_fmt(aa['range_b'][1])}"]
    else:
        lines.append(f"- No calibration exists for this model and benchmark: {why_not}. "
                     "Differences between conditions cannot be judged.")
    lines += ["", f"**Reading rule.** {READING_RULE}", ""]

    if not meta.get("calibrate") and len(conds) >= 2:
        lines += ["## Comparisons", "", "| Conditions | Difference of means | Verdict |", "|---|---|---|"]
        names = list(conds)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                x, y = conds[a], conds[b]
                lines.append(f"| {b} vs {a} | {y['mean'] - x['mean']:+.2f} | {_verdict(x, y, aa, noise)} |")
        lines.append("")

    lines += ["## How each run was made", "",
              "| Condition | # | Label | Answer from | Prompts answered | Timed out | Dirty sources |",
              "|---|---|---|---|---|---|---|"]
    for name, c in conds.items():
        for r in c["runs"]:
            prompts = ", ".join(f"{p.get('type')}→{'answered' if p.get('answered_with') is not None else 'unanswered'}"
                                for p in r.get("prompts") or []) or "none"
            dirty = ", ".join(p.get("name", "?") for p in r.get("parts") or [] if p.get("source_dirty"))
            lines.append(f"| {name} | {r['index']} | {scored[r['run_id']]['label']} | "
                         f"{r.get('answer_role') or 'nothing'} | {prompts} | "
                         f"{'yes' if r.get('timed_out') else 'no'} | {dirty or 'none'} |")
    lines += ["", "Answers are the longest assistant or thought message after the task "
              "(see `answer_pick` in runs.jsonl).", ""]

    lines += ["## Suggested Results rows", "",
              "To paste into the benchmark doc by hand — nothing writes it there.", "",
              "| Date | Model | Score | Time | Calls | Beyond the rubric | False claims | Notes |",
              "|---|---|---|---|---|---|---|---|"]
    day = min((str(r.get("started_at") or "")[:10] for r in records if r.get("started_at")),
              default=date.today().isoformat())
    for name, c in conds.items():
        t = None if c["duration"] is None else c["duration"] / 60
        fc = " / ".join(_fmt(v, 0) for v in c["false_claims"])
        br = [v for v in c["beyond"] if v is not None]
        note = f"n={len(c['scores'])}, benchmark runner"
        if c["timed_out"]:
            note += f", {c['timed_out']} timed out"
        lines.append(f"| {day} | {', '.join(c['models'])}, {name} | "
                     f"{' / '.join(_fmt(s) for s in c['scores'])} (mean {c['mean']:.2f}, blind sheet) | "
                     f"{_fmt(t)} min mean | {_fmt(c['turns'])} turns, {_fmt(c['calls'])} calls mean | "
                     f"{_fmt(statistics.fmean(br)) if br else '–'} mean | {fc} | {note} |")
    report = "\n".join(lines) + "\n"
    (out / "report.md").write_text(report)
    return report
