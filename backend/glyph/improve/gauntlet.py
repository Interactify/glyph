"""The gauntlet loop — iterate built work against a CONCRETE reference bar until it measures up.

Objective / Metric / Boundary, the three elements the pattern rests on:
  * OBJECTIVE — the initiative's own title plus the project's charter (already exist).
  * METRIC    — the deterministic floor gate (build/suite/boot), PLUS a fresh-context critic that
                compares the REAL rendered artifact against a reference, blind A/B.
  * BOUNDARY  — enforced in CODE here, never in the prompt: a round cap, a stall detector, and
                escalation to the human. A model asked to remember "stop after four rounds" is not a
                boundary.

Why a separate critic at all: the builder judging its own work defends its earlier decisions, so the
critic gets the artifact and the reference and NOTHING of the builder's reasoning. And it is shown the
two candidates under neutral labels in a randomised order, so it cannot simply flatter ours.

Everything here is pure or injected — no I/O, no model, no git — so the loop's decisions are testable.
The one exception is `project_reference_shots` below: reading the plan's OWN reference file off disk
is the feature, not a side effect around it, so that one function (and its private helpers) touches
the filesystem deliberately — never a model, never git, and never a write."""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path

#: Verdicts the critic can reach. `meets_bar` ends the loop happily; `below_bar` feeds the largest gap
#: back to a new builder round; `undecidable` means the comparison could not be made (missing shots,
#: unparseable answer) and must NOT be read as failure.
MEETS, BELOW, UNDECIDABLE = "meets_bar", "below_bar", "undecidable"

_CRITIC_SYSTEM = """You are judging the CRAFT of two designs, shown as screenshots. One is labelled A
and one is labelled B. You are NOT told which is which, and you must not speculate — judge only what
you can SEE.

They may show different products or different pages. That is expected: you are NOT comparing features,
content, or subject matter, and neither one is "wrong" for showing something else. Judge only the
execution — visual hierarchy, layout and spacing, typography, colour and contrast, consistency,
restraint, and overall polish — as a designer comparing two portfolios rather than two competitors.

Then answer STRICTLY as JSON and nothing else:

{"better": "A" | "B" | "tie",
 "confidence": "high" | "med" | "low",
 "largest_gap": "the single most important concrete change that would close the distance between the
                 weaker one and the stronger one — specific and actionable, not a platitude",
 "notes": "one or two sentences of justification"}

If the two are genuinely equivalent in quality, answer "tie". Never answer with anything but the JSON."""

def _extract_object(text: str) -> dict:
    """The LAST balanced {...} in the answer. A greedy first-brace-to-last-brace scan breaks on any
    reply that contains two objects — e.g. one that echoes the schema before answering — and a
    critic whose answer can't be parsed silently degrades the gauntlet into a no-op."""
    s = text or ""
    best: dict = {}
    for start, ch in enumerate(s):
        if ch != "{":
            continue
        depth = 0
        for end in range(start, len(s)):
            if s[end] == "{":
                depth += 1
            elif s[end] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        data = json.loads(s[start:end + 1])
                    except (json.JSONDecodeError, TypeError):
                        pass
                    else:
                        if isinstance(data, dict) and "better" in data:
                            best = data          # keep scanning: a later object wins over a schema echo
                    break
    return best


def build_comparison(ours: list[dict], reference: list[dict], *, ours_first: bool) -> tuple[list[dict], str]:
    """The critic's user message: both candidates under NEUTRAL labels, in a caller-chosen order.

    Returns (content, ours_label). `ours_first` is injected rather than randomised in here so the
    caller owns the randomness and tests stay deterministic. Shots are {"label", "data_url"} — the same
    shape _capture_design already produces.

    Both sides are trimmed to the SAME number of images: a reference captured from three sites (six
    shots) next to our two would tell the critic which is which by count alone, and the whole point is
    that it cannot."""
    ours = [s for s in (ours or []) if s.get("data_url")]
    reference = [s for s in (reference or []) if s.get("data_url")]
    n = min(len(ours), len(reference))
    ours, reference = ours[:n], reference[:n]
    first, second = (ours, reference) if ours_first else (reference, ours)
    ours_label = "A" if ours_first else "B"
    content: list[dict] = [{"type": "text", "text":
                            "Two candidates for the same surface. Judge which is better."}]
    for label, shots in (("A", first), ("B", second)):
        content.append({"type": "text", "text": f"=== Candidate {label} ==="})
        for s in shots:
            content.append({"type": "image_url", "image_url": {"url": s["data_url"]}})
    return content, ours_label


def read_verdict(raw: str, ours_label: str) -> dict:
    """Map the critic's blind answer back onto OUR work.

    A 'tie' counts as meeting the bar: the point of the reference is parity, not superiority, and
    demanding that Glyph beat its own benchmark would never terminate."""
    data = _extract_object(raw)
    better = str(data.get("better") or "").strip().upper()
    gap = str(data.get("largest_gap") or "").strip()
    notes = str(data.get("notes") or "").strip()
    if better not in ("A", "B", "TIE"):
        return {"verdict": UNDECIDABLE, "gap": "", "notes": notes,
                "reason": "the critic did not return a usable comparison"}
    if better == "TIE" or better == ours_label:
        return {"verdict": MEETS, "gap": "", "notes": notes,
                "reason": "matches or beats the reference"}
    if not gap:
        return {"verdict": UNDECIDABLE, "gap": "", "notes": notes,
                "reason": "the critic preferred the reference but named no concrete gap"}
    return {"verdict": BELOW, "gap": gap, "notes": notes,
            "reason": "the reference is still better — closing the largest gap"}


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (text or "").lower()))


def next_round(state: dict, verdict: dict, *, max_rounds: int, artifact_id: str = "") -> dict:
    """The BOUNDARY, in code. Given the loop's persisted state and this round's verdict, decide whether
    to run another builder round — and say why in words the feed and the human can read.

    `state` is the free-form bag persisted on the proposal: {rounds, last_gap, last_artifact}.
    `artifact_id` identifies what was just judged (the branch tip): if a round produced an identical
    artifact, the builder changed nothing and another round would spin — the same reasoning the plan
    executor's idempotency guard uses.

    Returns {'action': 'continue'|'accept'|'stop', 'reason', 'state'}."""
    rounds = int(state.get("rounds", 0) or 0)
    nxt = {**state, "rounds": rounds + 1, "last_gap": verdict.get("gap", ""),
           "last_artifact": artifact_id or state.get("last_artifact", "")}

    if verdict.get("verdict") == MEETS:
        return {"action": "accept", "reason": verdict.get("reason", "meets the bar"), "state": nxt}
    if verdict.get("verdict") == UNDECIDABLE:
        # Can't judge — never treat that as failure, and never burn rounds on it.
        return {"action": "accept", "reason": verdict.get("reason", "could not be judged"), "state": nxt}
    if rounds + 1 >= max_rounds:
        return {"action": "stop", "state": nxt,
                "reason": f"reached the {max_rounds}-round limit — handing it to you as it stands"}
    if artifact_id and artifact_id == state.get("last_artifact"):
        return {"action": "stop", "state": nxt,
                "reason": "the last round changed nothing — stopping rather than spinning"}
    if state.get("last_gap") and _norm(state["last_gap"]) == _norm(verdict.get("gap", "")):
        return {"action": "stop", "state": nxt,
                "reason": "the same gap came back unchanged — a new approach is needed, so this is yours"}
    return {"action": "continue", "reason": verdict.get("reason", ""), "state": nxt}


def round_directive(gap: str, notes: str, round_no: int, max_rounds: int) -> str:
    """What the NEXT builder is told. It gets the gap, not the critic's whole argument — and it is told
    it will be judged again, blind, against the same reference."""
    return (f"A fresh reviewer compared what you built against the project's quality reference and "
            f"judged the reference better (round {round_no} of {max_rounds}).\n\n"
            f"The single most important gap to close:\n{gap}\n"
            + (f"\nReviewer's note: {notes}\n" if notes else "")
            + "\nClose THAT gap specifically. Keep everything that already works, stay on the same "
              "branch, and keep the build and tests green. Your work will be compared against the "
              "reference again, blind, by a reviewer who does not see this message.")


# ---- the tree's own reference ----------------------------------------------------------------------
# A plan's quality goal carries `reference` on the leaves that improve toward it — "<file> vs <how to
# compare>", the same free-text shape `knowledge/plan_review.py` already validates is non-empty before
# a plan is accepted. When the file that text names has actually been WRITTEN (by the `makes_reference`
# leaf) and still exists on disk, that file — not a hand-captured screenshot — is the quality bar: it is
# the person's own repository, kept current by the plan itself, whereas a captured reference is frozen
# the moment someone clicked "capture" and never told to update again.

_IMAGE_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


def _resolve_reference_path(reference: str, root: str) -> Path | None:
    """The file a leaf's `reference` field names ("<path> vs <how to compare>", or just "<path>"),
    resolved under `root` — or None when the field is empty, the path is not a recognised image, it
    tries to leave `root` (an absolute path, or `..` walking out), or nothing exists there yet.

    The reference file belongs to the person's repository: this only ever READS it."""
    text = (reference or "").strip()
    if not text or not root:
        return None
    token = text.split(None, 1)[0]
    if not token or Path(token).is_absolute():          # would otherwise replace `root` outright
        return None
    if Path(token).suffix.lower() not in _IMAGE_MIME:
        return None
    try:
        root_real = Path(root).resolve()
        candidate = (root_real / token).resolve()
        candidate.relative_to(root_real)                # raises if `token` walked out of root
    except (OSError, RuntimeError, ValueError):
        return None
    return candidate if candidate.is_file() else None


def _reference_candidates(nodes: list, root: str) -> list[Path]:
    """Every existing reference file one task tree's leaves name, deduplicated but NOT yet reduced to
    a winner — the reducing is shared with the multi-tree case below, so one tree and many trees agree
    on the identical rule.

    `nodes` are TaskNode-shaped (duck-typed: children, reference) — only LEAVES are read, the same
    rule `plan_review._leaves` uses: a container's `reference` is inherited noise, never a file it
    wrote itself."""
    out: list[Path] = []
    for n in nodes or []:
        if getattr(n, "children", None):                # only a leaf delivers a file
            continue
        p = _resolve_reference_path(getattr(n, "reference", "") or "", root)
        if p is not None and p not in out:
            out.append(p)
    return out


def _shots_for_winner(candidates: list[Path]) -> list[dict]:
    """Reduce a set of candidate reference files to the single shot `build_comparison` expects, or
    `[]` when there are none — the caller's cue to fall back to the captured reference exactly as
    before.

    More than one candidate can be legitimate (more than one quality goal, or a target that was
    redone, or — once a project has run more than one planning session — the same file named again in
    a second tree). The most RECENTLY written one wins: a person can predict that without reading a
    line of this — "whichever one I captured or rebuilt last is the current bar" — and it is the only
    rule that keeps working after a quality goal's target changes and a later task rewrites it."""
    if not candidates:
        return []
    newest = max(candidates, key=lambda p: p.stat().st_mtime)
    try:
        data = newest.read_bytes()
    except OSError:
        return []
    mime = _IMAGE_MIME.get(newest.suffix.lower(), "image/png")
    # `path` is carried alongside the two keys `build_comparison` reads (it ignores anything else)
    # so a caller can NAME the file it actually compared against. Narration that says "the
    # reference" without saying which one is how a person came to read that their own capture had
    # been judged while the critic was in fact shown a plan file.
    return [{"label": newest.name, "path": str(newest),
             "data_url": f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"}]


def project_reference_shots(blueprint_bases: list[str], root: str) -> list[dict]:
    """The plan's OWN reference file, as the single shot `build_comparison` expects — or `[]` when no
    task tree names a reference file that exists on disk right now. Nothing here captures anything.

    Read over EVERY task tree a project's blueprint store holds, not one already-chosen tree —
    because nothing in this codebase names "the" session whose plan belongs to a project; a project
    can hold several, each with its own tree, and a person's reference file could be in any of them.

    Dissolves that instead of resolving it: a blueprint store is just `<base>/blueprints/<slug>/*.md`
    (`knowledge/blueprint.BlueprintStore`), so every slug under EVERY given base is read as its own
    tree and every existing reference file across all of them competes on one newest-wins rule — no
    session, no "which one is the plan" question.

    `blueprint_bases` is deliberately short and caller-supplied — `resolve_blueprint_base`'s own two
    candidates (a working directory's `.glyph`, and the project's global directory), never a wider
    walk of the disk. Cost is one `iterdir()` per base plus one `list_nodes` (a handful of small
    `*.md` reads) per slug found there — proportional to how many planning sessions this project has
    ever had, not to the size of anything on disk."""
    from glyph.knowledge.blueprint import BlueprintStore
    candidates: list[Path] = []
    for base in dict.fromkeys(b for b in (blueprint_bases or []) if b):
        store = BlueprintStore(base)
        try:
            slugs = [p.name for p in store.base.iterdir() if p.is_dir()]
        except OSError:
            continue
        for slug in slugs:
            for p in _reference_candidates(store.list_nodes(slug), root):
                if p not in candidates:
                    candidates.append(p)
    return _shots_for_winner(candidates)
