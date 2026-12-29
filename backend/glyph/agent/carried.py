"""What carries from one run into the next: the messages the model last saw.

Between runs the prompt used to be rebuilt from user and assistant rows only. Run N+1 then saw what
run N SAID and not what it SAW, so a claim with no tool call behind it read exactly like a checked
one — and every run start read its prompt cold, because the rebuilt prompt was not an extension of
the last one (spec: docs/superpowers/specs/2026-10-22-context-carries-evidence-design.md).

The snapshot is `{"messages": [...], "runs": [i, ...]}`: everything after the system prompt, as the
loop held it when the run ended, and the index where each run began. The system prompt is never
stored — it is rebuilt every run, so nothing stale (memory, plan phase, tool schemas) rides along.
"""
from __future__ import annotations

import json
import re

IMAGE_STAND_IN = "[image omitted]"


def _without_images(m: dict) -> dict:
    # Strip images AND completed-turn `reasoning_content`: per DeepSeek's Thinking Mode spec,
    # interleaved reasoning belongs to the active tool-call turn and is cleared once a new user
    # turn starts so prior turns stay lean and match the chat template's expectations.
    if "reasoning_content" in m:
        m = {k: v for k, v in m.items() if k != "reasoning_content"}
    c = m.get("content")
    if not isinstance(c, list):
        return m
    parts = [p if not (isinstance(p, dict) and p.get("type") == "image_url")
             else {"type": "text", "text": IMAGE_STAND_IN} for p in c]
    return {**m, "content": parts}


def snapshot_after_run(transcript: list[dict], history_len: int, prior: dict | None,
                       final_reply: str) -> dict:
    """The snapshot after a run whose loop ended holding `transcript` (system prompt first, then the
    `history_len` messages it was handed, then its own). `final_reply` is the answer the person read:
    the loop does not keep a final answer in its own list, so it is added here."""
    messages = [_without_images(m) for m in transcript[1:]]
    if prior and messages[:len(prior.get("messages") or [])] != [_without_images(m) for m in prior.get("messages") or []]:
        # The history this run was handed did not start from the snapshot (a failed rebuild fell
        # back to prose): its run indices describe a list that is no longer there.
        prior = None
    last_said = next((m.get("content") for m in reversed(messages) if m.get("role") == "assistant"), None)
    if final_reply and final_reply != last_said:
        messages.append({"role": "assistant", "content": final_reply})
    if prior:
        runs = list(prior.get("runs") or [0]) + [history_len]
    else:
        runs = [0] if history_len == 0 else [0, history_len]   # prose history before it: one block
    return {"messages": messages, "runs": sorted(set(runs))}


def history_from(snapshot: dict, rows: list[dict], covers_seq: int) -> list[dict]:
    """The next run's history: the snapshot's messages, then the prose written after it.

    `rows` are the session's message rows in order. The snapshot already holds every row up to
    `covers_seq` and the rows its own run wrote after (its final reply is persisted later than the
    snapshot), so prose starts at the first user row past `covers_seq` — a run that ended with no
    snapshot (a crash, an older code path). A user row inside the covered range that the snapshot
    does not hold is a message its run never took, and is kept. The last user row is the current
    task: run_agent appends it itself, so it is dropped here as `_build_history` always did."""
    msgs = [dict(m) for m in snapshot.get("messages") or []]
    said: set[str] = set()      # the user turns the snapshot holds, whole — never a substring of one
    led: list[str] = []         # text parts of a first turn that carried attachments
    for m in msgs:
        if m.get("role") != "user":
            continue
        if isinstance(m.get("content"), str):
            said.add(m["content"])
        elif isinstance(m.get("content"), list):
            led += [p.get("text") or "" for p in m["content"] if isinstance(p, dict) and p.get("type") == "text"]

    def _held(text: str) -> bool:
        return text in said or any(t == text or t.startswith(text + "\n") for t in led)
    convo = [r for r in rows if r.get("role") in ("user", "assistant") and not r.get("delegation_id")]
    tail: list[dict] = []
    started = False
    for r in convo:
        seq = r.get("seq")
        if not started:
            past = seq is not None and seq > covers_seq
            if r["role"] == "user" and past:
                started = True
            elif r["role"] == "user" and not _held(r["content"]) and seq is not None:
                tail.append({"role": "user", "content": r["content"]})
                continue
            else:
                continue
        tail.append({"role": r["role"], "content": r["content"]})
    if tail and tail[-1]["role"] == "user":
        tail = tail[:-1]
    return msgs + tail


#: Between-run compaction: it triggers when the carried history reaches TRIGGER x budget — the same
#: share at which a run trims itself (loop.py engages at 0.75), so nothing is cut between runs that
#: a run would not have cut anyway (the person: "not before it is necessary"). It compacts down to
#: TARGET x budget: stage 1's pointers lose nothing, and stage 2 folds only what they could not free,
#: so a shallow target keeps the most verbatim. Each compaction rewrites the prompt: one cold read.
TRIGGER = 0.75
TARGET = 0.5
KEEP_RUNS = 3

_HANDLE = re.compile(r'\s*<tool_response id="([^"]+)"')


def _result_id(m: dict) -> str | None:
    """The id of a tool result in either of the loop's shapes, or None for anything else."""
    c = m.get("content")
    if not isinstance(c, str):
        return None
    if m.get("role") == "tool":
        return m.get("tool_call_id")
    mo = _HANDLE.match(c) if m.get("role") == "user" else None
    return mo.group(1) if mo else None


def result_ids(snapshot: dict, keep_runs: int = KEEP_RUNS) -> list[str]:
    """The ids of the tool results stage 1 may trim: those before the last `keep_runs` runs."""
    end = _keep_from(snapshot, keep_runs)
    return [rid for m in snapshot["messages"][:end] if (rid := _result_id(m))]


def _keep_from(snapshot: dict, keep_runs: int) -> int:
    runs = snapshot.get("runs") or [0]
    return runs[-keep_runs] if len(runs) >= keep_runs else 0


def trim_tool_bodies(snapshot: dict, summaries: dict[str, str], target_tokens: int,
                     keep_runs: int = KEEP_RUNS) -> bool:
    """Stage 1, in place: old tool results become their headline plus a `recall("id")` pointer,
    oldest first, until the messages estimate under `target_tokens`. The last `keep_runs` runs are
    left whole. A result whose id has no stored event gets no pointer — advertising a recall that
    cannot resolve is a guaranteed failed call. Returns whether anything changed."""
    from glyph.agent.loop import _estimate_tokens
    msgs = snapshot["messages"]
    changed = False
    for i in range(_keep_from(snapshot, keep_runs)):
        if _estimate_tokens(msgs) < target_tokens:
            break
        m = msgs[i]
        rid = _result_id(m)
        c = m.get("content")
        if rid is None or len(c) <= 200 or "[full output saved" in c or "older result trimmed" in c:
            continue
        if rid in summaries:
            short = f'{summaries[rid]}  [full output saved — call recall("{rid}") to retrieve it]'
        else:
            short = c[:160].rstrip() + " …[older result trimmed to save space]"
        if m.get("role") == "user":
            # A text-paradigm result keeps its handle: it is how this result is found again (the
            # ledger of a later fold, the model reading which call it answers).
            short = f'<tool_response id="{rid}">\n{short}\n</tool_response>'
        if len(short) < len(c):
            msgs[i] = {**m, "content": short}
            changed = True
    return changed


FOLD_PROMPT = (
    "Summarise the earlier part of this work session for the agent that continues it. Keep decisions, "
    "open work, files touched and findings. A claim may be carried only together with the ledger line "
    "it rests on: write it as 'checked: … [recall(\"id\")]'. A claim with no ledger line behind it is "
    "written as 'said, not checked: …'. Where a later turn contradicted an earlier statement, keep only "
    "the correction. Output only the summary."
)

#: Test totals a runner prints, and how the ledger says them.
_TOTALS = ((re.compile(r"\b(\d+) failed\b"), "{} failed"), (re.compile(r"\b(\d+) passed\b"), "{} passed"),
           (re.compile(r"OK \((\d+) tests?"), "OK ({} tests)"))


def ledger_lines(events: list[dict]) -> list[str]:
    """One line per tool call, from its tool_events row — what was run and what it returned, in
    code, so a summary can rest on it and nothing in it was written by a model."""
    lines = []
    for e in events:
        try:
            args = json.loads(e.get("args_json") or "{}")
        except (TypeError, ValueError):
            args = {}
        try:
            res = json.loads(e.get("result_json") or "{}")
        except (TypeError, ValueError):
            res = {}
        args = args if isinstance(args, dict) else {}
        res = res if isinstance(res, dict) else {}
        if args.get("command"):
            what = str(args["command"])[:120]
        elif args.get("path"):
            what = f'{args.get("action") or ""} {args["path"]}'.strip()
        else:
            what = next((str(v)[:80] for v in args.values() if isinstance(v, (str, int, float))), "")
        status = f'exit {res["exit_code"]}' if "exit_code" in res else ("ok" if e.get("ok") else "failed")
        text = " ".join(str(res.get(k) or "") for k in ("stdout", "stderr", "output", "content"))[-4000:]
        totals = []
        for rx, said in _TOTALS:
            mo = rx.search(text)
            if mo:
                totals.append(said.format(mo.group(1)))
        extra = (" — " + ", ".join(totals)) if totals else ""
        lines.append(f'{e.get("tool")} {what} → {status}{extra}  [recall("{e.get("id")}")]')
    return lines


def folded_ids(snapshot: dict, keep_runs: int = KEEP_RUNS) -> list[str]:
    """Every tool call id in the part stage 2 folds — the calls as well as their results."""
    out: list[str] = []
    for m in snapshot["messages"][:_keep_from(snapshot, keep_runs)]:
        for tc in m.get("tool_calls") or []:
            if tc.get("id"):
                out.append(tc["id"])
        rid = _result_id(m)
        if rid:
            out.append(rid)
    return list(dict.fromkeys(out))


def _as_text(m: dict) -> str:
    c = m.get("content")
    if isinstance(c, list):
        c = " ".join(p.get("text", "") for p in c if isinstance(p, dict))
    calls = "".join(f'\n  call {tc.get("function", {}).get("name")}({tc.get("function", {}).get("arguments", "")[:300]})'
                    for tc in m.get("tool_calls") or [])
    return f'{m.get("role")}: {c or ""}{calls}'


#: The whole fold's bound. It runs outside the agent loop, where nothing else ends a stalled call,
#: and before a run starts; a cold read of 150k tokens on GLM-5.3-Flash is ~90 s per chunk, so 600 s
#: covers a fold of a few chunks and is still finite.
FOLD_TIMEOUT_S = 600.0


LEDGER_HEADER = "What was run (from the tool log, not from the summary):\n"
HEAD_PREFIX = "Summary of earlier work in this session (written when it was compacted):"


def _is_head(m: dict) -> bool:
    return m.get("role") == "user" and isinstance(m.get("content"), str) and m["content"].startswith(HEAD_PREFIX)


def _head_ledger(m: dict) -> list[str]:
    """The ledger lines an earlier fold wrote under its summary."""
    c = m["content"]
    i = c.find(LEDGER_HEADER)
    return [line for line in c[i + len(LEDGER_HEADER):].split("\n") if line.strip()] if i >= 0 else []


async def fold_oldest(snapshot: dict, llm, ledger: list[str], keep_runs: int = KEEP_RUNS,
                      chunk_tokens: int = 0, timeout_s: float = FOLD_TIMEOUT_S) -> dict:
    """Stage 2: the runs before the last `keep_runs` become ONE message — a summary by `llm` and,
    beside it, the ledger. The kept runs stay verbatim. A part bigger than `chunk_tokens` (0: no
    limit) is summarised in chunks, oldest first, each summary carried into the next.

    An earlier fold's ledger is carried forward whole: the log is the part that cannot lie, so it
    must not last only one fold. A part that is nothing but an earlier head is not folded again —
    a summary of a summary loses more each time and rewrites the prompt for nothing. And when the
    model fails or the whole fold runs past `timeout_s`, the snapshot comes back UNCHANGED: a busy
    server must never cost the session its oldest runs for good."""
    from glyph.agent.loop import _estimate_tokens
    from glyph.agent.offclock import bounded
    runs = snapshot.get("runs") or [0]
    if len(runs) <= keep_runs:
        return snapshot
    cut = runs[-keep_runs]
    old, kept = snapshot["messages"][:cut], snapshot["messages"][cut:]
    if all(_is_head(m) for m in old):
        return snapshot
    carried_lines = [line for m in old if _is_head(m) for line in _head_ledger(m)]
    ledger = list(dict.fromkeys(carried_lines + list(ledger)))
    chunks: list[list[dict]] = [[]]
    for m in old:
        if chunk_tokens and chunks[-1] and _estimate_tokens(chunks[-1] + [m]) > chunk_tokens:
            chunks.append([])
        chunks[-1].append(m)
    summary = ""
    try:
        async with bounded(timeout_s):      # the whole fold; not counting a wait at the video gate
            for chunk in chunks:
                body = "\n\n".join(_as_text(m) for m in chunk)
                if summary:
                    body = f"Summary so far:\n{summary}\n\nWhat followed:\n{body}"
                body += "\n\nLedger (from the tool log):\n" + "\n".join(ledger)
                turn = await llm.complete([{"role": "system", "content": FOLD_PROMPT},
                                           {"role": "user", "content": body}], [], None)
                summary = (turn.content or "").strip()
    except Exception:
        return snapshot
    if not summary:
        return snapshot
    head = f"{HEAD_PREFIX}\n\n{summary}\n\n{LEDGER_HEADER}" + "\n".join(ledger)
    return {"messages": [{"role": "user", "content": head}] + kept,
            "runs": [0] + [r - cut + 1 for r in runs[-keep_runs:]]}


#: How many tool calls one reply's log lists before it says how many more there were.
LOG_LINES = 12
#: How many of the latest replies get a log at all. The loop never trims a user-role message, so on a
#: small window the logs must be bounded across the whole history, not only per reply.
LOG_REPLIES = 8


def with_tool_logs(convo: list[dict], events: list[dict]) -> list[dict]:
    """Prose history for a model whose budget carries no transcripts, with what was actually run.

    `convo`: user/assistant rows (with `seq`), the current task already dropped. After each reply
    that rested on tool calls of the main run — the ones since the row before it — a short log from
    tool_events follows it, so even a small model can tell a reply that checked from one that only
    said. A sub-agent's calls are its own and are left out."""
    main = sorted((e for e in events if not e.get("delegation_id") and e.get("seq") is not None),
                  key=lambda e: e["seq"])
    replies = [i for i, r in enumerate(convo) if r["role"] == "assistant" and r.get("seq") is not None]
    logged = set(replies[-LOG_REPLIES:])
    out: list[dict] = []
    prev = None
    for idx, r in enumerate(convo):
        out.append({"role": r["role"], "content": r["content"]})
        seq = r.get("seq")
        if idx in logged:
            mine = [e for e in main if (prev is None or e["seq"] > prev) and e["seq"] < seq]
            if mine:
                lines = ledger_lines(mine)
                more = f"\n… and {len(lines) - LOG_LINES} more" if len(lines) > LOG_LINES else ""
                out.append({"role": "user", "content": "[tool log for the reply above]\n"
                            + "\n".join(lines[:LOG_LINES]) + more})
        if seq is not None:
            prev = seq
    return out
