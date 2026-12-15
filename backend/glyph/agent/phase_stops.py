"""Where a full-project run stops for the person to look, and what it tells them there.

Pure functions over the tree. The report is built from the record — task outcomes, the requirements
their `covers` name, the images their commits produced — never asked of a model: a line that stands
in for a phase of work must not be able to invent any of it."""
from __future__ import annotations

from glyph.agent.plan_ready import ready_leaves

_IMAGE = (".png", ".jpg", ".jpeg", ".webp")


def phase_of(nodes: list, node_id: str) -> str | None:
    by = {n.id: n for n in nodes}
    cur, seen = by.get(node_id), set()
    while cur is not None and cur.parent and cur.id not in seen:
        seen.add(cur.id)
        cur = by.get(cur.parent)
    return cur.id if cur is not None else None


def _leaves_under(nodes: list, root_id: str) -> list:
    return [n for n in nodes if not n.children and phase_of(nodes, n.id) == root_id]


def at_phase_boundary(nodes: list, prev_leaf_id: str | None, next_leaf_id: str | None) -> str | None:
    """The phase that just finished, or None — decided by the two leaves themselves.

    This used to be INFERRED: "the id-last top-level node that has any done leaf". One done leaf
    anywhere later in the tree — a fix task the engine added under a milestone, a task the person
    marked done by hand — made that answer wrong, and the phase report is a line that stands in for
    a whole phase of work. Worse, a later phase holding a done leaf also made the run skip its own
    boundary entirely, because the "is the next phase untouched" test read that leaf as progress.

    `prev_leaf_id` is the leaf that was executing when the predicate was last asked, i.e. the one
    that just finished; None on the first ask of a run, where nothing has finished yet."""
    if not prev_leaf_id or not next_leaf_id:
        return None
    prev, nxt = phase_of(nodes, prev_leaf_id), phase_of(nodes, next_leaf_id)
    if prev is None or nxt is None or prev == nxt:
        return None
    return prev


def phase_report(nodes: list, finished_id: str, next_id: str | None, ledger) -> str:
    by = {n.id: n for n in nodes}
    fin = by.get(finished_id)
    leaves = _leaves_under(nodes, finished_id)
    lines = [f"**Phase finished: {fin.title if fin else finished_id}**", ""]
    for n in leaves:
        if n.status == "cancelled":
            lines.append(f"- × {n.title} (cancelled)")     # neither done nor failed: dropped, with a reason
        else:
            lines.append(f"- {'✓' if n.status == 'done' else '✗ ' + n.status} {n.title}")
    raw_reqs = (getattr(ledger, "requirements", None) or getattr(ledger, "items", None) or []) if ledger else []
    reqs = {r.id: r for r in raw_reqs}
    covered = [reqs[c] for n in leaves if n.status == "done" for c in (n.covers or []) if c in reqs]
    if covered:
        lines += ["", "Requirements now met:"]
        seen = set()
        for r in covered:
            if r.id not in seen:
                seen.add(r.id)
                quote = getattr(r, "quote", "") or ""
                lines.append(f"- {r.id} {r.text}" + (f" — “{quote}”" if quote else ""))
    shots = [f for n in leaves for f in (n.result_files or []) if f.lower().endswith(_IMAGE)]
    if shots:
        lines += ["", "Images from this phase: " + ", ".join(dict.fromkeys(shots))]
    nxt = by.get(next_id) if next_id else None
    if nxt is not None:
        lines += ["", f"**Next: {nxt.title}**"]
        lines += [f"- {n.title}" for n in _leaves_under(nodes, nxt.id)][:20]
    lines += ["", "Say “fortsæt” to continue, tell me what to change first, or say to run the rest without stops."]
    return "\n".join(lines)


def make_should_pause(bp, slug, ledger, is_armed):
    """(predicate, state). The predicate is asked between leaves; when it stops for a phase
    boundary, `state` holds {"finished": <phase id>, "next": <phase id>} for the report.

    The predicate REMEMBERS which leaf was next each time it is asked, so on the following ask
    that same leaf is the one that just finished — which is how the boundary is known rather than
    inferred from done-ness scattered around the tree. Which leaf is next: `next_id` when the
    caller knows it (the rolling pool names the leaf it is about to start — a leaf it launched a
    moment ago is still `todo` until its task runs, and must not be taken for the next one),
    else the first leaf `plan_ready.ready_leaves` gives, with the phase gate while stops are armed:
    the one the executor takes. `last` is None on the first ask of a run: nothing has finished
    yet, so a run resumed at the start of a phase never reports the previous phase it did not run.

    A boundary is only reported for a phase whose every leaf has finished (done or blocked): a
    phase that can only go on once a later one has (its own waits say so) did not finish because
    the next leaf is elsewhere, and "Phase finished" would be a line about work still to come."""
    state: dict = {}
    seen: dict = {"last": None}

    def should_pause(next_id: str | None = None) -> bool:
        state.pop("finished", None)
        nodes_now = bp.list_nodes(slug)
        stops = bool(ledger is not None and ledger.phase_stops)
        if next_id is not None:
            nxt = next((n for n in nodes_now if n.id == next_id), None)
        else:
            _ready = ready_leaves(nodes_now, phases=stops)
            nxt = _ready[0] if _ready else None
        prev, seen["last"] = seen["last"], (nxt.id if nxt is not None else None)
        if is_armed():
            return True
        if not stops or nxt is None:
            return False
        fin = at_phase_boundary(nodes_now, prev, nxt.id)
        if fin and all(n.status in ("done", "blocked") for n in _leaves_under(nodes_now, fin)):
            state.update(finished=fin, next=phase_of(nodes_now, nxt.id))
            return True
        return False

    return should_pause, state
