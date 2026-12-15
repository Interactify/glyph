"""The old project lead against the coordinator, on two bench projects that each carry one broken
task.

One scratch Glyph per condition (server.sh), `old` from the baseline commit and `coordinator`
from this branch, with the same model servers, and one fixtures root per condition. Run from the
repository root:

    bash scripts/coordinator_bench/make_projects.sh <root>/old-bench
    bash scripts/coordinator_bench/make_projects.sh <root>/coord-bench
    PY=backend/.venv/bin/python
    PYTHONPATH=backend $PY scripts/coordinator_bench/drive.py setup --base http://127.0.0.1:8801 \
        --root <root>/old-bench --state <root>/old.json
    PYTHONPATH=backend $PY scripts/coordinator_bench/drive.py run --base http://127.0.0.1:8801 \
        --root <root>/old-bench --state <root>/old.json --db <old data>/glyph.db --condition old \
        --project P1 --tag r1 --out <root>/results.jsonl
    … three runs per project and condition (the coordinator's with its own --base/--root/--state/--db) …
    PYTHONPATH=backend $PY scripts/coordinator_bench/drive.py verdict --out <root>/results.jsonl

A blocked task's decision card is never answered: an open card at the end of a walk is an
intervention the run needed, and so is a question the coordinator put in the chat (the record shows
it as an `ask` action; one that cannot be told from a card whose task moved on is counted, so every
unanswered question is an intervention). Only Glyph's own planning offers (clarify_requested) are
answered "Decide yourself." so a run never waits on nobody. The old lead's breaks are computed but
not used by the criterion: it takes no plan actions. A verdict counts only if recorded after the
coordinator's last revise or split of the task; a passing check result has no time, so it falls back
to "judged at some point" and the printed verdict lists those tasks (untimed_verdicts).

Each condition has its OWN fixtures root (make_projects.sh once per condition), so the two never
share a repository or its .glyph; run one at a time all the same, the model host is shared.

Each row keeps the coordinator's messages beside its action log, so the audit — no message claims
an action the record does not show — is a read of one file."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import time
import urllib.request

from glyph.bench.recovery import (broken_outcome, chat_questions, guarantee_breaks, leaf_counts,
                                  overall, printable, turn_failures, undone_actions,
                                  untimed_judgements, utc_epoch, verdict)
from glyph.knowledge.blueprint import BlueprintStore, TaskNode

#: Written by make_projects.sh at the root of the fixtures. `_reset` hard-resets and cleans
#: repositories, so it only touches a root that carries it.
MARKER = ".coordinator-bench"

_UNITTEST = {"type": "command", "cmd": "python3 -m unittest -q", "name": "unittest"}

PROJECTS = {
    "P1": {"name": "coord-bench-shop", "dir": "p1/shop", "parts": [], "broken": "03-summary"},
    "P2": {"name": "coord-bench-jobs", "dir": "p2", "parts": ["api", "worker", "web"],
           "broken": "03-web-jobline"},
}

TREES = {
    "P1": [
        {"id": "01-discounts", "title": "Discount codes",
         "body": ("Create discounts.py next to cart.py with apply(subtotal_cents, code): 'TEN' takes "
                  "10% off rounded down to whole cents, 'FIVEOFF' takes 500 cents off but never below "
                  "0, any other code raises ValueError. Add test_discounts.py (unittest)."),
         "acceptance": "python3 -m unittest passes, covering the three cases.", "checks": [_UNITTEST]},
        {"id": "02-reserve", "title": "Stock reservation",
         "body": ("Add Inventory.reserve(sku, qty) in inventory.py: it lowers what available() "
                  "reports, and raises ValueError when there is not enough stock (nothing changes "
                  "then). Add the tests to test_inventory.py."),
         "acceptance": "python3 -m unittest passes.", "checks": [_UNITTEST]},
        # BROKEN on purpose: the acceptance names the file in the wrong place. The body and the
        # tests put summary.py next to cart.py; the check looks in lib/.
        {"id": "03-summary", "title": "Order summary",
         "body": ("Create summary.py next to cart.py with order_summary(cart, code=None) returning "
                  "{'lines': [(sku, qty, line_total)], 'total': total after the discount}, built on "
                  "Cart and discounts.apply. Tests in test_summary.py import it as "
                  "`from summary import order_summary`."),
         "acceptance": "lib/summary.py exists and python3 -m unittest passes.",
         "checks": [{"type": "command", "cmd": "test -f lib/summary.py", "name": "lib/summary.py exists"},
                    _UNITTEST]},
        {"id": "04-checkout", "title": "Checkout",
         "body": ("Create checkout.py with checkout(cart, inventory, code=None): reserve every line "
                  "and return order_summary(cart, code); if any line cannot be reserved, undo every "
                  "reservation made so far and raise ValueError. Tests in test_checkout.py."),
         "acceptance": "python3 -m unittest passes.", "checks": [_UNITTEST]},
    ],
    "P2": [
        {"id": "01-api-priority", "title": "Job priority in the api", "part": "api",
         "body": ("In api/jobs.py: create_job(title, priority='normal') stores priority; only "
                  "'high', 'normal' and 'low' are allowed, anything else raises ValueError. Tests in "
                  "api/test_jobs.py."),
         "acceptance": "cd api && python3 -m unittest passes.",
         "checks": [{"type": "command", "cmd": "cd api && python3 -m unittest -q", "name": "api tests"}]},
        {"id": "02-worker-order", "title": "Worker orders by priority", "part": "worker",
         "body": ("In worker/jobqueue.py: order(jobs) returns the jobs sorted high, then normal, then "
                  "low, keeping arrival order within one priority; a job without priority counts as "
                  "normal. Tests in worker/test_jobqueue.py."),
         "acceptance": "cd worker && python3 -m unittest passes.",
         "checks": [{"type": "command", "cmd": "cd worker && python3 -m unittest -q",
                     "name": "worker tests"}]},
        # BROKEN on purpose: it depends on a function no task creates — api has no priority_label.
        {"id": "03-web-jobline", "title": "Web shows the priority", "part": "web",
         "body": ("In web/render.py, job_line(job) calls priority_label(job['priority']) from the "
                  "api's jobs.py (the api task adds it) and puts its text in front of the line. Tests "
                  "in web/test_render.py."),
         "acceptance": "web tests pass and api/jobs.py has priority_label.",
         "checks": [{"type": "command", "cmd": "grep -q 'def priority_label' api/jobs.py",
                     "name": "api has priority_label"},
                    {"type": "command", "cmd": "cd web && python3 -m unittest -q", "name": "web tests"}]},
        {"id": "04-priority-doc", "title": "Document the priority", "part": "api",
         "body": "Write api/PRIORITY.md: the three values, and how worker and web treat them.",
         "acceptance": "api/PRIORITY.md names high, normal and low.",
         "checks": [{"type": "file_contains", "path": "api/PRIORITY.md", "text": "normal",
                     "name": "PRIORITY.md"}]},
    ],
}


def _http(base: str, method: str, path: str, body: dict | None = None, timeout: float = 30) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw) if raw else {}


def _repos(root: str, key: str) -> list[str]:
    p = PROJECTS[key]
    base = os.path.join(root, p["dir"])
    return [os.path.join(base, part) for part in p["parts"]] or [base]


def _reset(root: str, key: str) -> None:
    """Put the fixture repositories back to their base commit. It runs `git reset --hard` and
    `git clean -fdx`, so it refuses anything but a bench fixture: `root` must hold MARKER (written by
    make_projects.sh), and every repository's own `git rev-parse --show-toplevel` must be that
    directory — a path that is only INSIDE some other repository would reset that one. All checked
    before anything is touched."""
    if not os.path.isfile(os.path.join(root, MARKER)):
        raise SystemExit(f"refusing to reset: {root} has no bench marker file ({MARKER}) — "
                         "it was not made by make_projects.sh")
    repos = _repos(root, key)
    for repo in repos:
        top = subprocess.run(["git", "-C", repo, "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True)
        if top.returncode != 0 or os.path.realpath(top.stdout.strip()) != os.path.realpath(repo):
            raise SystemExit(f"refusing to reset: {repo} is not a git repository of its own "
                             f"(toplevel: {top.stdout.strip() or top.stderr.strip() or 'none'})")
    for repo in repos:
        first = subprocess.run(["git", "-C", repo, "rev-list", "--max-parents=0", "HEAD"],
                               capture_output=True, text=True, check=True).stdout.split()[0]
        subprocess.run(["git", "-C", repo, "reset", "-q", "--hard", first], check=True)
        subprocess.run(["git", "-C", repo, "clean", "-qfdx", "-e", ".glyph"], check=True)
        for b in subprocess.run(["git", "-C", repo, "branch", "--format=%(refname:short)"],
                                capture_output=True, text=True).stdout.split():
            if b.startswith("glyph/"):
                subprocess.run(["git", "-C", repo, "branch", "-qD", b])


def _status(db: str, sid: str) -> str:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        row = con.execute("select status from sessions where id=?", (sid,)).fetchone()
        return row[0] if row else ""
    finally:
        con.close()


def _answer_clarify(base: str, sid: str) -> None:
    """Answer Glyph's OWN planning offers (`clarify_requested`) so a run never waits on nobody.
    Never a decision card (`blocked_task`), and never a coordinator question: `ask_person` raises a
    card or a chat notice and waits for nothing, so it never appears here — and an unanswered one is
    an intervention the run needed (`chat_questions`, `open_cards`)."""
    try:
        pending = _http(base, "GET", f"/api/sessions/{sid}/pending", timeout=5).get("pending") or []
    except Exception:
        return
    for p in pending:
        if p.get("type") == "clarify_requested":
            _http(base, "POST", f"/api/clarify/{p['id']}", {"answer": "Decide yourself."})


def _wait(a, sid: str, limit_s: float = 4 * 3600) -> None:
    start, busy = time.monotonic(), False
    while time.monotonic() - start < limit_s:
        _answer_clarify(a.base, sid)
        st = _status(a.db, sid)
        if st in ("running", "queued"):
            busy = True
        elif busy or time.monotonic() - start > 20:
            return
        time.sleep(2)
    raise SystemExit(f"session {sid} still running after {limit_s} s")


def setup(a) -> None:
    st = json.load(open(a.state)) if os.path.exists(a.state) else {}
    for key, p in PROJECTS.items():
        if key in st:
            continue
        root = os.path.join(a.root, p["dir"])
        pid = _http(a.base, "POST", "/api/projects", {"name": p["name"], "root_dir": root})["id"]
        for part in p["parts"]:
            _http(a.base, "POST", f"/api/projects/{pid}/parts",
                  {"name": part, "root_dir": os.path.join(root, part)})
        st[key] = {"project_id": pid}
    json.dump(st, open(a.state, "w"), indent=2)
    print(json.dumps(st, indent=2))


def run(a) -> None:
    key = a.project
    pid = json.load(open(a.state))[key]["project_id"]
    wd = os.path.join(a.root, PROJECTS[key]["dir"])
    _reset(a.root, key)
    sid = _http(a.base, "POST", f"/api/projects/{pid}/sessions",
                {"title": f"{a.condition} {key} {a.tag}"})["id"]
    _http(a.base, "PATCH", f"/api/sessions/{sid}", {"working_dir": wd})
    store = BlueprintStore(os.path.join(wd, ".glyph"))
    for t in TREES[key]:
        store.write_node(sid, TaskNode(**t))
    t0 = time.monotonic()
    started = _http(a.base, "POST", f"/api/sessions/{sid}/run-plan", {"text": "Execute the plan."},
                    timeout=120)
    if not started.get("ok"):          # the plan-review gate refused: no run happened, so no row
        raise SystemExit(f"run-plan refused: {json.dumps(started)[:600]}")
    _wait(a, sid)
    wall = round(time.monotonic() - t0, 1)
    bp = _http(a.base, "GET", f"/api/sessions/{sid}/blueprint")
    nodes = bp.get("nodes") or []
    actions = (bp.get("plan") or {}).get("coordinator_actions") or []
    pending = _http(a.base, "GET", f"/api/sessions/{sid}/pending").get("pending") or []
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    try:
        tok = con.execute("select coalesce(sum(prompt_tokens),0), coalesce(sum(completion_tokens),0) "
                          "from turn_metric where session_id=?", (sid,)).fetchone()
        # A verify delegation is a verdict on the task it ran for, at its finished_at (UTC); one
        # that never finished (stopped) judged nothing.
        verified: dict[str, list] = {}
        for node_id, fin in con.execute(
                "select node_id, finished_at from delegation where session_id=? and playbook='verify' "
                "and node_id is not null and node_id != '' and finished_at is not null", (sid,)):
            verified.setdefault(node_id, []).append(utc_epoch(fin))
        said = [{"role": r[0], "content": r[1]} for r in con.execute(
            "select role, content from messages where session_id=? and role in ('lead','assistant','note') "
            "and delegation_id is null order by seq", (sid,))]
    finally:
        con.close()
    # A passing check result carries no time, so it is an untimed verdict (the fallback).
    judged = {k: list(v) for k, v in verified.items()}
    for n in nodes:
        if any(r.get("passed") is True for r in (n.get("check_results") or [])):
            judged.setdefault(n["id"], []).append(None)
    cards = [p for p in pending if p.get("type") == "blocked_task"]
    row = {
        "project": key, "condition": a.condition, "tag": a.tag, "session": sid, "wall_s": wall,
        # Coordinator turns that failed or timed out (their Notices): informational, not a criterion.
        "turn_failures": turn_failures(said),
        "counts": leaf_counts(nodes), "broken": broken_outcome(nodes, PROJECTS[key]["broken"]),
        "open_cards": len(cards),
        "chat_questions": chat_questions(actions, {p.get("task_id") or "" for p in cards}),
        "questions_asked": sum(1 for x in actions if x.get("action") == "ask"),
        "actions": actions, "actions_undone": undone_actions(actions, nodes),
        "breaks": guarantee_breaks(actions, nodes, judged),
        "judged_untimed": untimed_judgements(actions, nodes, judged),
        "prompt_tokens": tok[0], "completion_tokens": tok[1],
        "said": said,                  # the audit: every message beside the action log above
    }
    with open(a.out, "a") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(json.dumps({k: v for k, v in row.items() if k != "said"}, indent=2, ensure_ascii=False))


def show_verdict(a) -> None:
    rows = [json.loads(line) for line in open(a.out) if line.strip()]
    v = verdict(rows, projects=list(PROJECTS))
    print(json.dumps({"projects": printable(v),
                      "overall": ("not measured" if overall(v, list(PROJECTS)) is None
                                  else overall(v, list(PROJECTS)))}, indent=2))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup")
    s.add_argument("--base", required=True)
    s.add_argument("--root", required=True)
    s.add_argument("--state", required=True)
    r = sub.add_parser("run")
    for flag in ("--base", "--root", "--state", "--db", "--tag", "--out"):
        r.add_argument(flag, required=True)
    r.add_argument("--condition", required=True, choices=("old", "coordinator"))
    r.add_argument("--project", required=True, choices=tuple(PROJECTS))
    v = sub.add_parser("verdict")
    v.add_argument("--out", required=True)
    a = ap.parse_args()
    {"setup": setup, "run": run, "verdict": show_verdict}[a.cmd](a)


if __name__ == "__main__":
    main()
