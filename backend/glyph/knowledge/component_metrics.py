"""Evidence that a component has outgrown itself, accumulated across runs.

The strongest signal is the one the system already measures: a task inside component X that could
not fit in one focused context and had to be split. That is a measured failure of this layer's own
goal, so it is worth persisting.

Counters are idempotent per (session_id, node_id): a retry loop must never be able to manufacture
its own split evidence. Written only by code — never by a model."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

#: A split is only evidence about the COMPONENT once it has happened repeatedly, across more than
#: one session. One badly written task is not a bad boundary.
SPLIT_THRESHOLD = 3
SESSION_THRESHOLD = 2


@dataclass
class ComponentMetrics:
    splits: dict[str, int] = field(default_factory=dict)          # component id -> split count
    sessions: dict[str, list[str]] = field(default_factory=dict)  # component id -> session ids
    seen: list[str] = field(default_factory=list)                 # "session:node" idempotency keys


class MetricsStore:
    """Lives in Glyph's own project dir, not the user's repo: this is observation, not architecture,
    and it must never dirty the working tree (which would jam the clean-tree guards)."""

    def __init__(self, project_dir: str):
        self.path = Path(project_dir) / "components" / "metrics.json"

    def load(self) -> ComponentMetrics:
        if not self.path.is_file():
            return ComponentMetrics()
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return ComponentMetrics()
        return ComponentMetrics(splits={k: int(v) for k, v in (d.get("splits") or {}).items()},
                                sessions={k: list(v) for k, v in (d.get("sessions") or {}).items()},
                                seen=list(d.get("seen") or []))

    def save(self, m: ComponentMetrics) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"splits": m.splits, "sessions": m.sessions,
                                         "seen": m.seen[-500:]}, indent=2) + "\n",
                             encoding="utf-8")

    def record_split(self, component_ids: list[str], session_id: str, node_id: str) -> bool:
        """Attribute one context-overflow split to its component(s). Returns False when this exact
        (session, node) was already counted — the retry guard."""
        if not component_ids or not session_id or not node_id:
            return False
        key = f"{session_id}:{node_id}"
        m = self.load()
        if key in m.seen:
            return False
        m.seen.append(key)
        for cid in component_ids:
            m.splits[cid] = m.splits.get(cid, 0) + 1
            sess = m.sessions.setdefault(cid, [])
            if session_id not in sess:
                sess.append(session_id)
        self.save(m)
        return True

    def over_threshold(self) -> list[tuple[str, int, int]]:
        """[(component_id, splits, distinct_sessions)] for components with enough evidence."""
        m = self.load()
        out = []
        for cid, n in sorted(m.splits.items()):
            sessions = len(m.sessions.get(cid, []))
            if n >= SPLIT_THRESHOLD and sessions >= SESSION_THRESHOLD:
                out.append((cid, n, sessions))
        return out
