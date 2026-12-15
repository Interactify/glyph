"""Outcome memory — the loop learns from what the human accepts vs rejects, so it stops re-proposing
what you keep throwing away and leans into what you keep merging. A small per-project ledger of
accept/reject decisions by category, turned into a bounded bias on the value score. Deterministic +
transparent; the bias never overrides business value (capability priority still dominates)."""
from __future__ import annotations

import json
from pathlib import Path


class OutcomeStore:
    def __init__(self, project_dir: str):
        self.path = Path(project_dir) / "outcomes.json"

    def load(self) -> dict:
        if not self.path.is_file():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8")).get("by_category", {})
        except (OSError, json.JSONDecodeError):
            return {}

    def record(self, category: str, accepted: bool) -> None:
        """Tally one human decision on a proposal in `category`."""
        if not category:
            return
        data = self.load()
        row = data.setdefault(category, {"accepted": 0, "rejected": 0})
        row["accepted" if accepted else "rejected"] += 1
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"by_category": data}, indent=2), encoding="utf-8")


def outcome_bias(by_category: dict, *, min_sample: int = 3, weight: int = 20) -> dict:
    """category → bias in roughly [-weight/2, +weight/2]. A category the human mostly ACCEPTS gets a
    positive nudge; mostly REJECTS, negative. Below `min_sample` decisions it stays 0 (don't learn from
    noise). Bounded so it tunes ordering without overriding capability priority (which is ×100)."""
    out: dict = {}
    for cat, row in (by_category or {}).items():
        acc = int(row.get("accepted", 0))
        rej = int(row.get("rejected", 0))
        total = acc + rej
        if total < min_sample:
            continue
        out[cat] = round((acc / total - 0.5) * weight, 1)   # ratio 1.0 → +weight/2; 0.0 → -weight/2
    return out
