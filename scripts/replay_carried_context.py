"""Replay a real session's runs through the carried-context code and compare run-start prompts.

Read-only against ~/.glyph/glyph.db (opened with mode=ro). For each run (a user row and what
followed it up to the next) it rebuilds what the loop held — the user turn, each main-thread tool
call with its result capped as the loop caps it against the budget, the thoughts before them, the
final reply — saves it with `carried.snapshot_after_run`, and before the next run applies the same
between-run compaction `_build_history` does (stage 1 `trim_tool_bodies`, stage 2 `fold_oldest`
with a stub model). It prints, per run, the start size today (turn_metric's first prompt of the
run, the server's own count) beside the start size carried, and which stage fired.

    PYTHONPATH=backend backend/.venv/bin/python scripts/replay_carried_context.py <session_id> [--budget N]

It ends with a claims block: for each claim, whether the last run's carried prompt holds the claim,
a tool call or result naming its subject, and the person's correction.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3

from glyph.agent import carried
from glyph.agent.loop import _cap_result_payload, _estimate_tokens

#: claim -> (subject searched in tool calls/results, text of the person's or model's correction)
CLAIMS = {
    "public_path": ("public_path", "Fjern også public_path-advarslen"),
    "/login is SSO": ("/login", "Min anbefaling var forkert"),
}


class _Stub:
    async def complete(self, messages, tools, on_token=None, *a, **k):
        from glyph.agent.llm import AssistantTurn
        return AssistantTurn(content="(stub summary)", tool_calls=[], usage={})


def _rows(db, session):
    msgs = db.execute("SELECT id, role, content, seq, delegation_id FROM messages WHERE session_id = ? "
                      "AND role IN ('user','assistant','thought') ORDER BY seq", (session,)).fetchall()
    tools = db.execute("SELECT id, tool, args_json, result_json, ok, summary, seq, delegation_id FROM tool_events "
                       "WHERE session_id = ? AND delegation_id IS NULL ORDER BY seq", (session,)).fetchall()
    return [dict(r) for r in msgs], [dict(r) for r in tools]


def _runs(msgs, tools):
    users = [m for m in msgs if m["role"] == "user" and not m["delegation_id"]]
    for i, u in enumerate(users):
        end = users[i + 1]["seq"] if i + 1 < len(users) else 10 ** 12
        mine = [m for m in msgs if u["seq"] < m["seq"] < end and not m["delegation_id"]]
        calls = [t for t in tools if u["seq"] < t["seq"] < end]
        yield u, mine, calls


def _transcript(u, mine, calls, gate):
    """What the loop held for this run, in timeline order (thoughts ride on the next call)."""
    items = sorted([("m", m["seq"], m) for m in mine] + [("t", t["seq"], t) for t in calls], key=lambda x: x[1])
    out = [{"role": "user", "content": u["content"]}]
    pending = ""
    reply = ""
    for kind, _seq, x in items:
        if kind == "m" and x["role"] == "thought":
            pending += x["content"]
        elif kind == "m" and x["role"] == "assistant":
            reply = x["content"]
        elif kind == "t":
            out.append({"role": "assistant", "content": pending, "tool_calls": [
                {"id": x["id"], "type": "function", "function": {"name": x["tool"], "arguments": x["args_json"] or "{}"}}]})
            pending = ""
            out.append({"role": "tool", "tool_call_id": x["id"],
                        "content": _cap_result_payload(x["result_json"] or "", x["id"], gate, x["summary"] or "")})
    return out, reply


def _first_prompt(db, session, start, end):
    row = db.execute("SELECT prompt_tokens, bill FROM turn_metric WHERE session_id = ? AND delegation_id IS NULL "
                     "AND created_at >= ? AND created_at < ? ORDER BY created_at LIMIT 1",
                     (session, start, end)).fetchone()
    return (row["prompt_tokens"], json.loads(row["bill"] or "[]")) if row else (None, [])


async def main(session: str, budget: int) -> None:
    db = sqlite3.connect("file:" + os.path.expanduser("~/.glyph/glyph.db") + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    msgs, tools = _rows(db, session)
    by_id = {t["id"]: t for t in tools}
    created = {r["id"]: r["created_at"] for r in db.execute(
        "SELECT id, created_at FROM messages WHERE session_id = ? AND role = 'user'", (session,))}
    users = [m for m in msgs if m["role"] == "user" and not m["delegation_id"]]
    snap = None
    stages = {"stage1": 0, "stage2": 0}
    print(f"{'run start':16} {'today':>8} {'carried':>8}  stage")
    for i, (u, mine, calls) in enumerate(_runs(msgs, tools)):
        stage = ""
        if snap is not None and _estimate_tokens(snap["messages"]) >= carried.TRIGGER * budget:
            target = int(carried.TARGET * budget)
            summaries = {k: (by_id[k]["summary"] or by_id[k]["tool"]) for k in carried.result_ids(snap) if k in by_id}
            if carried.trim_tool_bodies(snap, summaries, target):
                stage, stages["stage1"] = "1", stages["stage1"] + 1
            if _estimate_tokens(snap["messages"]) >= target:
                ledger = carried.ledger_lines([by_id[k] for k in carried.folded_ids(snap) if k in by_id])
                snap = await carried.fold_oldest(snap, _Stub(), ledger, chunk_tokens=int(0.5 * budget))
                stage, stages["stage2"] = stage + "+2", stages["stage2"] + 1
        history = list(snap["messages"]) if snap else []
        end = created.get(users[i + 1]["id"], "9999") if i + 1 < len(users) else "9999"
        today, bill = _first_prompt(db, session, created.get(u["id"], ""), end)
        fixed = sum(b.get("tokens", 0) for b in bill if b.get("name") != "history")
        carried_start = fixed + _estimate_tokens(history + [{"role": "user", "content": u["content"]}])
        print(f"{created.get(u['id'], '')[:16]:16} {today or 0:>8} {carried_start:>8}  {stage}")
        own, reply = _transcript(u, mine, calls, budget)
        snap = carried.snapshot_after_run([{"role": "system", "content": ""}] + history + own,
                                          len(history), snap, reply)
    print(f"\ncompactions: stage 1 x{stages['stage1']}, stage 2 x{stages['stage2']}; "
          f"last carried size {_estimate_tokens(snap['messages']):,} (estimate)")
    print("\nclaims in the carried prompt after the last run:")
    for name, (subject, correction) in CLAIMS.items():
        said = sum(1 for m in snap["messages"] if m["role"] == "assistant" and subject in (m.get("content") or ""))
        seen = sum(1 for m in snap["messages"] if (m["role"] == "tool" and subject in (m.get("content") or ""))
                   or any(subject in (tc["function"]["arguments"] or "") for tc in m.get("tool_calls") or []))
        fixed_ = any(correction in (m.get("content") or "") for m in snap["messages"])
        print(f"  {name:14} said in {said} replies; tool calls/results naming it: {seen}; correction present: {fixed_}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("session")
    ap.add_argument("--budget", type=int, default=300_000)
    a = ap.parse_args()
    asyncio.run(main(a.session, a.budget))
