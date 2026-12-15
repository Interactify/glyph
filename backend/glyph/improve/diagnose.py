"""The diagnostic run: an ordinary Glyph agent, pointed at ONE part, that works out what that
repository actually is and records it — instead of the user being asked a technical question about
their own codebase.

The deterministic scanner recovers seams between repositories. It cannot know that Laravel serves
`routes/api*.php` under `/api`, that `out/_next/` is build output, or which hosts are ours. Sub-project
1 shipped the durable, evidence-linked artifact that carries those facts; this is what writes it.

The judgement is an agent's; everything in this module is the scaffolding around it — the two gates
that decide a part needs looking at, the brief, the dispatch, the live feed, and the one place that
publishes a refreshed map."""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from pathlib import Path

DIAGNOSE_KIND = "diagnose"


def publish_scan(project_dir_path: str, project_id: str, result: dict, broadcast=None) -> None:
    """Write a scan result where the panel reads it, refresh the advisory proposals, and say so.

    Two callers: the scan endpoint, and `save_orientation` after it has re-measured. Without the
    second, the user presses Scan, the diagnosis works out the `/api` prefix, and the map on screen
    still says zero matched seams.

    It deliberately does NOT evaluate the diagnosis trigger — that lives in the endpoint, so a
    diagnostic run can never cause another diagnostic run (§1.7)."""
    import json

    from glyph.improve.integration_scan import CATEGORY, proposals
    from glyph.knowledge.improve import ProposalStore

    path = os.path.join(project_dir_path, "integrations_scan.json")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)
    # `replace_for_categories` refreshes only the `proposed` entries in this category, so a re-scan
    # never resurrects a dismissed finding or clobbers an in-flight fix.
    ProposalStore(project_dir_path).replace_for_categories({CATEGORY}, proposals(result))
    if broadcast is not None:
        try:
            broadcast({"type": "integrations_updated", "project_id": project_id})
        except Exception:                       # noqa: BLE001 - a dead socket must not lose the map
            pass


# ---- the live feed ---------------------------------------------------------
# The scan today is a disabled "Scanning…" button with no events at all. A run that thinks and
# executes in the background needs more than that: the user is on the Integrations panel, not in the
# session, and the answer to "I cannot see what it is doing" is the feed, not a gate. Same shape as
# `_capability_log` / `_autopilot_log` in server.py — in-process memory, mirrored into the
# REST GET so a reload rehydrates, because the socket has no replay.
LOG_CAP = 80
_logs: dict[str, list[dict]] = {}


def log(project_id: str, text: str, *, kind: str = "info", live: bool = True,
        broadcast=None) -> None:
    """One narration line. `live=False` on the terminal line is what stops the pulsing dot — the
    frontend is told rather than left inferring it from the line's wording."""
    line = {"t": time.time(), "text": text, "kind": kind}
    buf = _logs.setdefault(project_id, [])
    buf.append(line)
    del buf[:-LOG_CAP]
    if broadcast is not None:
        try:
            broadcast({"type": "diagnose_progress", "project_id": project_id,
                       "line": line, "live": live})
        except Exception:                       # noqa: BLE001 - narration must never break a run
            pass


def log_lines(project_id: str) -> list[dict]:
    return list(_logs.get(project_id, []))


def clear_log(project_id: str) -> None:
    _logs.pop(project_id, None)


_ARGS_PREVIEW = 90


def narrator(project_id: str, broadcast):
    """Turn one run's event payloads into feed lines.

    Takes the already-serialised dict the engine broadcasts (not the pydantic event), so it can be
    hung off `emit` with no import of the events module and no risk of raising into a run."""
    def narrate(data: dict) -> None:
        try:
            t = data.get("type")
            if t == "tool_call_start":
                raw = str(data.get("args_raw") or "").replace("\n", " ")
                if len(raw) > _ARGS_PREVIEW:
                    raw = raw[:_ARGS_PREVIEW] + "…"
                log(project_id, f"{data.get('tool', '?')} {raw}".strip(), broadcast=broadcast)
            elif t == "assistant_message_complete":
                # A sub-agent's final message is a REPORT to the orchestrator, not a finding. What
                # belongs in the feed is what the orchestrator concluded, and its tool calls above.
                if data.get("delegation_id") or data.get("internal"):
                    return
                text = " ".join(str(data.get("content") or "").split())
                if text:
                    log(project_id, text[:300], broadcast=broadcast)
            elif t == "run_error" and not data.get("delegation_id"):
                log(project_id, str(data.get("message") or "the run failed"),
                    kind="error", live=False, broadcast=broadcast)
            elif t == "run_finished" and not data.get("delegation_id"):
                log(project_id, "Finished.", kind="success", live=False, broadcast=broadcast)
        except Exception:                       # noqa: BLE001 - never raise into emit
            pass
    return narrate


# ---- the two gates ---------------------------------------------------------
#: How many parts one user-initiated scan may spend model time on. Pressing Scan used to be free;
#: it is not any more, and this is the honest bound on the cost.
MAX_PER_SCAN = 2

EMPTY_NOTE = ("Nothing here needed explaining: the scan matched or accounted for everything it "
              "found in this repository, so no diagnostic run was spent on it.")

#: Fix round 1, CRITICAL (corrected in round 2 — see `maybe_diagnose`). Gate 2 can read empty
#: PRECISELY BECAUSE an existing derived row's claims are the reason the seams match — an incomplete
#: row from a run that died mid-way, or a complete one whose cited file merely went stale (the user
#: edited it; the claim itself still holds). Writing a fresh empty row on that path would destroy
#: verified `path_prefixes` / `build_dirs` / `own_hosts` and assert the opposite, permanently, since
#: the replacement is complete with no evidence and can never go stale. The scan that just ran
#: applied those claims and found nothing left unexplained — that IS the claims still doing their
#: job, a stronger check than the byte hash it refreshes. NOT TRUE for every claim, though: this
#: note is only ever written for a row that is purely additive (`path_prefix` / `own_host`) — a row
#: carrying a `build_dir` claim is deliberately left untouched instead, because `build_dir` is
#: subtractive and this scan cannot see what it hides. See `maybe_diagnose`.
REVERIFIED_NOTE = ("Recorded claims kept: this scan applied them and found nothing left to explain "
                   "for this part. That is a stronger check than the evidence hash refreshed "
                   "alongside them, which only asks whether the bytes moved.")


#: Parts this scan could not get to. `MAX_PER_SCAN` bounds the model time one Scan press can spend,
#: which is a deliberate cost decision — but it was only ever announced in the narration feed, and
#: `LOG_CAP` keeps 80 lines and trims the oldest. The loop enqueues its runs and logs the deferral
#: immediately, then those runs emit hundreds of tool-call lines that push the message out. What the
#: user was left with was two parts reading "Nothing recorded yet" and nothing anywhere saying why —
#: identical to a part nobody had ever scanned. This file is the same fact, written where a reload
#: can still find it.
QUEUE_FILE = "diagnose_queue.json"


def record_queue(project_dir_path: str, names: list[str]) -> None:
    """Replace the queue outright. Each scan states the whole truth about what it left waiting, so a
    part explained this time stops claiming to be waiting — nothing else revises this file."""
    path = Path(project_dir_path) / QUEUE_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"deferred": list(names)}, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass          # a hint the panel can live without; never worth failing a finished scan


def queued_parts(project_dir_path: str) -> list[str]:
    """Part names waiting for the next scan, or [] when there is nothing to say."""
    try:
        data = json.loads((Path(project_dir_path) / QUEUE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    names = data.get("deferred") if isinstance(data, dict) else None
    return [str(n) for n in names] if isinstance(names, list) else []


def is_unexplained(orientation, root: str, *, situation: str = "") -> bool:
    """Gate 1. A part is unexplained when it has no orientation, a DERIVED one that is incomplete
    (a run that was stopped, timed out or died mid-way), a DERIVED one written for a situation that
    has since moved, or a DERIVED one whose cited files changed.

    A `declared` orientation is never overwritten — a human wrote it, the same rule every other
    hand-declared row in Glyph follows. The situation
    clause sits BELOW that check for the same reason: a human's row is never reopened by anything.

    `situation` is the caller's `situation_fingerprint(signals)` for the scan being evaluated. Only
    the free "nothing here needed explaining" record carries one (`Orientation.situation`), and it
    is the whole reason that record is safe to write: an evidence-free row can never go stale, so
    without this clause it silenced its part for every future situation as well as the one it was
    written for — and gate 1 short-circuits before gate 2 is consulted, so a neighbour's claim
    revealing a signal for this part could never be acted on. Tasks 7 and 8 pinned that reopen
    property by calling `unexplained_signals`/`already_diagnosing` directly; this is what makes it
    reachable from `maybe_diagnose`, which is the only caller in production."""
    from glyph.knowledge.orientation import stale_evidence

    if orientation is None:
        return True
    if orientation.source != "derived":
        return False
    if not orientation.complete:
        return True
    if orientation.situation and situation and orientation.situation != situation:
        return True
    return bool(stale_evidence(orientation, root))


def _shared_dir(files: list[str]) -> str:
    """The deepest directory every one of these paths sits under, or "" when they do not share one.

    Read off the paths, never guessed — a directory named here is one that literally contains all of
    them, so it is safe to hand to a model as a fact. A single file contributes its own directory; a
    file at the root contributes nothing, which correctly collapses the whole answer to "".
    """
    parts = [f.replace("\\", "/").strip("/").split("/")[:-1] for f in files if f]
    if not parts or not all(parts):
        return ""
    shared = parts[0]
    for other in parts[1:]:
        keep = 0
        for a, b in zip(shared, other):
            if a != b:
                break
            keep += 1
        shared = shared[:keep]
        if not shared:
            return ""
    return "/".join(shared)


def unexplained_signals(result: dict, part: str) -> list[str]:
    """Gate 2, read out of the scan result the endpoint already holds: what did not line up FOR THIS
    PART. An empty list means there is nothing here for a run to work out.

    A kind is only a signal when NOTHING of that kind matched anywhere — a solution whose HTTP seams
    already join has no HTTP mystery, even if one route is genuinely dead. `external` is excluded: an
    external edge is consumer-only by construction (the producer is somebody else's server), so it is
    permanently orphan-consumer and would nominate every part forever."""
    from collections import defaultdict

    produced: dict[str, int] = defaultdict(int)
    consumed: dict[str, int] = defaultdict(int)
    matched: set[str] = set()
    for e in result.get("edges") or []:
        kind = e.get("kind", "")
        if e.get("state") == "matched":
            matched.add(kind)
        for s in e.get("producers") or []:
            if s.get("part") == part:
                produced[kind] += 1
        for s in e.get("consumers") or []:
            if s.get("part") == part:
                consumed[kind] += 1

    out: list[str] = []
    for kind in sorted(set(produced) | set(consumed)):
        if kind in matched or kind == "external":
            continue
        if produced.get(kind):
            out.append(f"{produced[kind]} {kind} producer(s) declared in {part}, and no {kind} seam "
                       f"matched anywhere in the solution")
        if consumed.get(kind):
            out.append(f"{consumed[kind]} {kind} consumer(s) in {part} call something, and no {kind} "
                       f"seam matched anywhere in the solution")

    skips = [s for s in (result.get("skipped") or []) if s.get("part") == part]
    if skips:
        reasons = sorted({str(s.get("reason") or "") for s in skips})
        # Say WHERE, not just how many. The count and the reason alone are true and unactionable:
        # the claim that fixes this is `build_dir`, and recording one requires a directory. Without
        # it the model has to go hunting, and on a real solution it did not — it left build_dirs as
        # ["node_modules", "vendor"] while all 24 unreadable files sat under `public/js`, the
        # compiled output of the app's own frontend. That was the blind spot that mattered most:
        # the callers of the routes this same scan then reported as unused were inside it.
        where = _shared_dir([str(s.get("file") or "") for s in skips])
        out.append(f"{len(skips)} file(s) or construct(s) in {part} the scan could not read "
                   f"({', '.join(reasons)})" + (f", all under `{where}`" if where else ""))

    mine = {ext: [f for f in files if f.startswith(part + "/")]
            for ext, files in (result.get("unchecked") or {}).items()}
    n = sum(len(v) for v in mine.values())
    if n:
        exts = ", ".join(sorted(ext for ext, v in mine.items() if v))
        out.append(f"{n} file(s) in {part} have no transport-aware extractor ({exts})")
    return out


def situation_fingerprint(signals: list[str]) -> str:
    """What "the same situation" means, as something comparable. Order-independent, because the
    signal list's order is an implementation detail of how it was gathered."""
    joined = "|".join(sorted(str(s) for s in signals))
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()[:10]


# ---- the run ---------------------------------------------------------------
def brief_for(part: str, root: str, other_parts: list[dict], signals: list[str]) -> str:
    """What the run is told. Roughly sixty lines of the whole feature — the rest is scaffolding.

    Everything here that reads like an assertion was measured: the 0 → 19 from a path prefix, and the
    asymmetry between a claim that makes more seams match and one that only makes the scanner see
    less. Guidance, not a gate: the real defence is that the orientation is visible, correctable in
    one place, and the scan is re-run so the result is on screen."""
    others = "\n".join(f"  - {p.get('name')}: {p.get('root_dir')}" for p in other_parts) or "  (none)"
    found = "\n".join(f"  - {s}" for s in signals)
    return f"""Work out what the repository at {root} actually is, and record it.

This is part `{part}` of a multi-repository solution. Glyph's deterministic scanner has just read
every part and joined the ends it could recognise. It cannot know how a framework resolves its paths,
which directories hold build output, or which hosts belong to this solution — so where those things
mattered it reported a gap rather than guessing. Your job is to find the facts that close the gap,
prove them, and write them down.

THE OTHER PARTS OF THIS SOLUTION (their checkouts, for cross-checking a seam):
{others}

WHAT DID NOT LINE UP FOR {part}:
{found}

HOW TO WORK
You have the ordinary tool set — `files`, `code_search`, `shell`, `delegate`. Use them the way you
would if you were sitting in this repository yourself: read the routing, read the build config, run a
grep, count something. `{root}` is your working directory.

Do NOT write anything into {root}, or into any other part's checkout. Everything you learn is
recorded through `save_orientation`, which stores it in Glyph's own data directory. A repository
Glyph was asked to understand is not one Glyph may edit.

WHAT A GOOD CLAIM LOOKS LIKE
Prefer a claim that makes MORE seams match. A claim whose only effect is that the scanner sees LESS
cannot be checked that way, because seeing less always looks like an improvement — so it needs a file
that names it.

Concretely, and each of these has been measured:
  - `path_prefix` is the strongest kind. A Laravel `RouteServiceProvider` that wraps
    `routes/api.php` in `->prefix('api')` means every route declared there is served under `/api`,
    even though the file says `Route::get('me')`. Recording that took matched HTTP seams from 0 to 19
    across four real repositories.
  - `own_host`: a TRUE host makes a seam match — the host is stripped and the path joins its
    producer. A fabricated one does not. But note what the numbers cannot tell you: ANY non-empty
    host list reclassifies every unlisted host as third-party, so the advisory counts fall whether
    your entry is right or wrong. Add only a host you have read in a config file.
  - `build_dir`: recording one takes the "could not read" count DOWN, not up, because a skipped
    directory's files are never opened at all. A wrong claim and a correct one look identical here.
    So a build_dir claim needs a file that names the directory as build output — a `next.config.*`, a
    `vite.config.*`, a `.gitignore` entry, a build script. Nothing else will do.

EVIDENCE
Every claim but a `note` needs `evidence`: the part-relative path(s) of the file(s) you read it out
of. `save_orientation` hashes them and refuses a path it cannot read, so a claim you cannot point at
cannot be saved.

DELEGATION
If a question is self-contained — "what does this provider do to that route group?" — hand it to
`delegate`, which runs it in its own context and returns its finding. What comes back is a REPORT,
not a fact. Before you act on it, or write it into `save_orientation`, check it yourself with the
cheapest check that would fail if the report were wrong: open the file it names, grep for the symbol
it claims exists, run the count again.

RECORDING
Call `save_orientation` once per claim, as soon as you have verified one. It re-runs the whole scan
itself and hands you back the measured before and after, so what lands in the record is what the code
computed. Writing as you go means a run that is stopped or times out keeps everything it verified.

Set `complete=true` on your LAST call, and only then. If, having looked, you conclude there is
nothing here worth recording, say so with a single
`save_orientation(claim="note", note="<what you looked at, and why nothing needed recording>",
complete=true)`. That is a real and useful answer, and it is what stops this part being asked again.
A run that ends without a `complete=true` call is treated as unfinished and will be retried.

Finish with a short plain answer: what this repository turned out to be, what you recorded, and what
the measurement did to the map."""


async def already_diagnosing(db, project_id: str, part_id: str, fingerprint: str, *,
                             has_orientation: bool) -> bool:
    """Two guards over one query, both about not doing the same work twice.

    OPEN — a second run for this part would race the first one's read-modify-write of
    `orientation.json` (`OrientationStore.save` has no lock), so one at a time.

    SPENT — a FINISHED run for this exact situation that wrote no orientation at all. §1.5 wants a
    run that died mid-way retried, and gate 1 delivers that: it leaves an incomplete derived
    orientation, which re-qualifies. But a run that produced nothing leaves gate 1 nothing to see, so
    an unchanged situation would relaunch it on every scan forever. The fingerprint is what makes
    "unchanged" computable; a changed situation — or the user's reset — is what lets it try again.
    "Changed" includes a part whose OWN code and orientation never moved at all: `unexplained_signals`
    reads a kind-level `matched` set built across every edge in the solution, so a claim recorded
    against a DIFFERENT part can flip whether one of this part's several signals is reported, while
    its other signals stand — the list shrinks rather than empties, the fingerprint still changes,
    and this guard correctly reopens it. Only when the vanishing signal was the part's LAST one does
    the list empty to `[]` and gate 2 have nothing left to dispatch.

    `has_orientation` means this part has ANY orientation row at all — not a COMPLETE one. Gate 1
    (`is_unexplained`) already retries an incomplete-derived row on its own, so once a part has a
    row, the SPENT guard's job here is done and it steps aside; narrowing this to "a complete row"
    would leave an incomplete-derived part double-guarded by two different mechanisms reading two
    different signals of the same fact. The caller computes it as
    `OrientationStore(project_dir).get(part_name) is not None` — never `orientation.complete`."""
    for s in await db.list_sessions(project_id):
        if s.get("kind") != DIAGNOSE_KIND or s.get("part_id") != part_id:
            continue
        if s.get("status") in ("queued", "running"):
            return True
        if not has_orientation and fingerprint and fingerprint in (s.get("brief") or ""):
            return True
    return False


async def dispatch_diagnostic_run(db, engine, project_id: str, part: dict, signals: list[str], *,
                                  other_parts: list[dict], broadcast=None) -> dict:
    """Create the run and hand it to the queue. Same three moves as
    `improve.dispatch.dispatch_review_run`: create_session with the gating kind, set the working
    directory, enqueue the directive.

    `verify=False` for the same reason a review skips it: the artifact is the orientation, and
    `save_orientation` has already measured it structurally. A second model judging "did you deliver"
    would add cost and no evidence."""
    name = str(part.get("name") or "")
    root = str(part.get("root_dir") or "")
    if not name or not os.path.isdir(root):
        return {"ok": False, "session_id": None,
                "error": "a part is an existing checkout, and this one is not there"}
    fingerprint = situation_fingerprint(signals)
    session_id = uuid.uuid4().hex
    # The fingerprint rides in `brief` so it is both readable in the session list and comparable by
    # `already_diagnosing`. It is a sentence, not a bare hash, because `brief` reaches the prompt.
    await db.create_session(
        session_id, project_id, f"Diagnose: {name}"[:80], kind=DIAGNOSE_KIND, part_id=part["id"],
        brief=f"Working out what {name} is. Situation {fingerprint}: " + "; ".join(signals))
    await db.set_session_working_dir(session_id, root)
    log(project_id, f"Diagnosing {name} — {signals[0] if signals else 'unexplained'}",
        broadcast=broadcast)
    await engine.enqueue(session_id, project_id, brief_for(name, root, other_parts, signals),
                         verify=False)
    return {"ok": True, "session_id": session_id, "error": ""}


async def wire_save_orientation(tool, db, project_id: str, part_id: str, project_dir_path: str,
                                broadcast=None) -> bool:
    """Point one `save_orientation` at one part. Fail-closed: when the session names no part, or a
    part that has gone, the tool is left unwired and refuses — a writer that does not know which part
    it may write is worse than no writer."""
    parts = await db.list_parts(project_id)
    mine = next((p for p in parts if p.get("id") == part_id), None)
    if mine is None or not os.path.isdir(str(mine.get("root_dir") or "")):
        return False
    tool.project_dir = project_dir_path
    tool.project_id = project_id
    tool.part = str(mine.get("name") or "")
    tool.root = str(mine.get("root_dir") or "")
    # Every part, not just this one: a seam has two ends, and a claim about this repository is only
    # worth anything if it changes what the WHOLE solution's map says.
    tool.parts = {str(p["name"]): str(p["root_dir"]) for p in parts
                  if (p.get("root_dir") or "") and os.path.isdir(p["root_dir"])}
    tool.broadcast = broadcast
    return bool(tool.part and tool.parts)


async def maybe_diagnose(db, engine, project_id: str, result: dict, *, project_dir_path: str,
                         broadcast=None) -> list[str]:
    """The trigger, at the end of a scan the USER started. No button; the user rejected one.

    Called from the scan endpoint and nowhere else — `publish_scan`, which is what a diagnostic run's
    tool calls after it re-measures, deliberately cannot reach this, so a diagnostic run never causes
    another diagnostic run (§1.7).

    Pressing Scan now spends model time on a button that used to be free. `MAX_PER_SCAN` is the
    honest bound on that, and the project reset is the escape hatch."""
    from glyph.knowledge.orientation import Orientation, OrientationStore, confine_evidence

    # A scan the user started is a new episode. `log_lines` is mirrored into
    # GET /api/projects/{id}/integrations and the store's `load` sets `log: res.diagnose_log ?? []`,
    # so without this the panel opens with the PREVIOUS diagnosis's 80 lines — terminal "Finished."
    # included — sitting above the new run. This is `clear_log`'s only production caller.
    clear_log(project_id)

    store = OrientationStore(project_dir_path)
    current = store.load()
    scanned = set(result.get("parts") or [])
    parts = await db.list_parts(project_id)
    started: list[str] = []
    deferred: list[str] = []
    for part in parts:
        name = str(part.get("name") or "")
        root = str(part.get("root_dir") or "")
        if name not in scanned or not os.path.isdir(root):
            continue
        # Gate 2 is read BEFORE gate 1 now, because gate 1 needs the fingerprint: a
        # "nothing here needed explaining" row silences the SITUATION it was written for, and this
        # is the situation being compared against it. `unexplained_signals` is pure arithmetic over
        # the result dict the caller already holds, so reading it for every part costs nothing.
        signals = unexplained_signals(result, name)
        fingerprint = situation_fingerprint(signals)
        existing = current.get(name)
        if not is_unexplained(existing, root, situation=fingerprint):
            continue
        if not signals:
            if existing is None:
                # Gate 1 says this part is unexplained; gate 2 says there is nothing here to
                # explain. Recording that as a finished derived orientation is the same conclusion a
                # run would reach, for no model time — and it is what stops the part re-qualifying
                # on every future scan. §1.5 counts "nothing here needed explaining" as reaching a
                # conclusion. There is nothing recorded yet, so there is nothing to destroy.
                #
                # The fingerprint rides along because that is the whole extent of what this row
                # knows: nobody looked at this repository. Gate 2 read empty at this moment, and it
                # is a SOLUTION-WIDE reading — `unexplained_signals` checks each kind against one
                # global `matched` set — so a claim recorded against a DIFFERENT part can reveal a
                # signal here without anything in this part moving. An evidence-free row can never
                # go stale, so without the fingerprint this record silenced its part permanently and
                # went on asserting "nothing here needed explaining" about a part the scan had a
                # signal for.
                store.save(Orientation(part=name, source="derived", complete=True, note=EMPTY_NOTE,
                                       situation=fingerprint))
            elif existing.build_dirs:
                # Fix round 2: NEVER re-verify a row carrying a build_dir claim this way.
                # `path_prefix` and `own_host` are ADDITIVE — they make a seam MATCH, so an
                # empty-signals scan that had them applied really did check them. `build_dir` is
                # SUBTRACTIVE by construction: `integration_scan.is_skipped` filters its files out
                # BEFORE any extractor runs, so an excluded file never shows up as matched,
                # unchecked, OR skipped — it is invisible to this scan, not verified-clean. Re-hashing
                # and completing it here would mark an over-broad build_dir claim fresh on the
                # strength of a check that structurally cannot see what it hides. So this row is left
                # exactly as it is — no re-hash, no complete=True — and gate 1 keeps calling it
                # unexplained until a human looks or the situation genuinely changes. Under-reporting
                # is the accepted cost of a check that cannot see what it excludes.
                pass
            else:
                # A derived row can reach here holding REAL, purely-additive claims (path_prefix /
                # own_host): incomplete (a run that died mid-way) or complete-but-stale (its cited
                # file merely changed). Gate 2 reading empty is not "nothing was ever found" — it is
                # those claims still doing their job. Keep them, re-hash the evidence against the
                # files as they are now (the same "a re-cited path wins with its fresh hash" rule
                # `save_orientation` applies), and mark it complete: this scan's empty result is the
                # verification.
                #
                # Whole-branch review, IMPORTANT 1: through `confine_evidence(require_readable=True)`
                # and not a bare `sha_of`, because that is the guard that exists to refuse exactly
                # this — `sha_of` returns "" for a file it cannot read, `stale_evidence` reads "" as
                # stale, and `save_orientation.py` refuses to record one for the stated reason that
                # "a derived orientation resting on an unreadable file would be unexplained
                # forever". Re-hashing bare wrote that "" here, kept the row complete AND permanently
                # stale so it re-entered this branch on every scan, and appended REVERIFIED_NOTE each
                # time — a durable record growing by a paragraph per Scan press while asserting
                # "nothing left to explain" about a part whose cited file is gone. When it refuses,
                # take the same action as the subtractive branch above: leave the row exactly as it
                # is, `complete` unchanged, and write no note. (It also confines the path, which the
                # old `os.path.join(root, e.path)` did not: a hand-edited `../` or absolute evidence
                # path was hashed from outside the repository.)
                refreshed, unreadable = confine_evidence(
                    root, [e.path for e in existing.evidence], require_readable=True)
                if unreadable:
                    continue
                # Written once, however many times a part legitimately goes stale and is re-checked.
                # A cited file the user edits sends the row through here again — appending
                # unconditionally grew a user-visible record by one identical paragraph per edit.
                note = existing.note
                if REVERIFIED_NOTE not in note:
                    note = f"{note}\n{REVERIFIED_NOTE}" if note else REVERIFIED_NOTE
                store.save(Orientation(part=name, path_prefixes=existing.path_prefixes,
                                       build_dirs=existing.build_dirs,
                                       own_hosts=existing.own_hosts, evidence=refreshed, note=note,
                                       source="derived", complete=True))
            continue
        # Past this point the part has real signals, and any "nothing here needed explaining" record
        # it carries is now FALSE — the situation it was written for has moved, which is the only
        # reason gate 1 let us this far. Remove it rather than re-dating it. Two things follow, and
        # both are the point:
        #   - the durable artifact the OrientationCard renders stops asserting the opposite of what
        #     the scan shows. Nothing else revises it: this feature ships no reset here, and the row
        #     was written by code rather than by a run that could correct itself.
        #   - `has_orientation` goes back to False, which switches the SPENT guard in
        #     `already_diagnosing` back ON. That guard — a finished run for this exact situation that
        #     wrote no orientation at all — is the only thing stopping a run that concluded nothing
        #     being relaunched on every Scan press, and it is gated on there being no row. Re-dating
        #     the fingerprint instead would leave it switched off.
        # It restores exactly the state the part was in before the free record was written, which is
        # the honest one: nobody has looked at this repository, and now something does not line up.
        # Guarded on the row holding no claims, so this can never be a path that destroys one — the
        # Critical of Task 10's review. Unreachable today (`save_orientation` clears `situation` when
        # it records a claim), and cheap enough to keep unreachable.
        if (existing is not None and existing.situation
                and not (existing.path_prefixes or existing.build_dirs or existing.own_hosts)):
            store.delete(name)
            current.pop(name, None)
            existing = None
        if len(started) >= MAX_PER_SCAN:
            deferred.append(name)
            log(project_id,
                f"{name} also needs explaining — it will be looked at on the next scan.",
                broadcast=broadcast)
            continue
        if await already_diagnosing(db, project_id, part["id"], fingerprint,
                                    has_orientation=existing is not None):
            continue
        if engine is None:
            continue
        others = [p for p in parts if p.get("id") != part.get("id")
                  and str(p.get("name") or "") in scanned]
        try:
            res = await dispatch_diagnostic_run(db, engine, project_id, part, signals,
                                                other_parts=others, broadcast=broadcast)
        except Exception as exc:                        # noqa: BLE001 - one part's raising dispatch
            # must not cost every part after it in the loop. There is no button here and no response
            # the user is reading, so the feed is the only channel this failure can reach.
            log(project_id, f"{name}: could not start a diagnostic run — {type(exc).__name__}: {exc}",
                kind="error", broadcast=broadcast)
            continue
        if res.get("ok"):
            started.append(name)
    # Written once, at the end, and unconditionally — an empty list is the statement "nothing is
    # waiting", which is exactly what a part explained this time needs the panel to stop saying.
    record_queue(project_dir_path, deferred)
    return started
