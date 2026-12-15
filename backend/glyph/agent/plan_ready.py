"""Which plan leaves may start now — every scheduling rule of the plan runner, decided in code.

The planner says what each task needs finished first (`TaskNode.after`). Nothing else here is a
judgement: no components, no repositories, no proof that two tasks are independent. The rules:

- A leaf waits for every id in its own `after` and in every ancestor's `after` to be DONE (or
  cancelled: settled with a reason, and nothing will ever run it). An id that is not in the tree is
  no wait (a deleted task must not park the plan for ever).
- A leaf whose own `after` is None (not said — every task written before the field) waits until
  the leaf before it in tree order has FINISHED (done, blocked or cancelled): exactly how the walk ran before,
  where a blocked task did not stop the ones after it. Unless that leaf lies outside a container
  of this one that DOES say what it waits for: that container's `after` governs how its tasks
  start (the pieces of a split leaf say nothing, and must not wait for what the leaf did not).
- A leaf with a `reference` waits for every earlier leaf that `makes_reference` to finish.
- An engine-added fix task (`fix_for` = milestone M) waits for every other leaf under M to finish
  (M's other fix tasks excepted, and any unstated leaf after it in tree order: each would wait for
  the other for ever), and runs alone (`runs_alone`).

While phase stops are armed (`phases=True`), a leaf of a later top-level phase also waits until
every leaf of the phases before it has finished — unless an earlier phase can only go on once a
later one has (its own waits say so): then the next phase that can go, goes.

Pure functions over `store.list_nodes(slug)`; none of them raises on a malformed tree."""
from __future__ import annotations

#: What an `after` waits for. A cancelled task is settled and nothing runs it — waiting for it to be
#: done would park every task after it for ever, as a deleted one would.
_SATISFIED = ("done", "cancelled")
#: What an unstated wait (the leaf before) waits for: settled, or blocked.
_FINISHED = ("done", "blocked", "cancelled")


def _by_id(nodes) -> dict:
    return {n.id: n for n in nodes}


def tree_order(nodes) -> list:
    """The leaves in walk order: depth first from the roots along each node's `children`, then any
    leaf no root reaches, in the order given. Mirrors BlueprintStore._leaves_in_order."""
    by_id = _by_id(nodes)
    roots = [n for n in nodes if not n.parent or n.parent == n.id or n.parent not in by_id]
    out: list = []
    seen: set[str] = set()

    def dfs(node) -> None:
        if node.id in seen:
            return
        seen.add(node.id)
        if not node.children:
            out.append(node)
            return
        for cid in node.children:
            child = by_id.get(cid)
            if child is not None:
                dfs(child)

    for r in roots:
        dfs(r)
    for n in nodes:
        if not n.children and n.id not in seen:
            out.append(n)
            seen.add(n.id)
    return out


def _ancestors(node, by_id) -> list:
    out, seen = [], {node.id}
    cur = by_id.get(node.parent) if node.parent else None
    while cur is not None and cur.id not in seen:
        out.append(cur)
        seen.add(cur.id)
        cur = by_id.get(cur.parent) if cur.parent else None
    return out


def _leaves_under(node_id: str, by_id) -> list[str]:
    node = by_id.get(node_id)
    if node is None:
        return []
    if not node.children:
        return [node.id]
    out: list[str] = []
    stack, seen = [node_id], set()
    while stack:
        cur = by_id.get(stack.pop())
        if cur is None or cur.id in seen:
            continue
        seen.add(cur.id)
        if cur.children:
            stack.extend(cur.children)
        else:
            out.append(cur.id)
    return out


def _explicit(node, by_id) -> list[str]:
    """Ids this leaf needs DONE: its own `after` and every ancestor's, known ids only, in order."""
    ids: list[str] = []
    for src in [node, *_ancestors(node, by_id)]:
        for i in (src.after or []):
            if i in by_id and i not in ids:
                ids.append(i)
    return ids


def _waits_for_previous(node, by_id, order: list, pos) -> bool:
    """Does this leaf wait for the leaf before it in tree order? Only when its own `after` is
    unstated, and no container of it that the previous leaf lies OUTSIDE says what it waits for:
    such a container's `after` is what governs its tasks' start. A split leaf's pieces say nothing;
    the leaf itself said `[]` (or named what it needs) — its first piece must not wait for the
    task before the leaf, nor deadlock with an earlier task that waits for the leaf."""
    if node.after is not None or not pos:
        return False
    prev = order[pos - 1]
    around_prev = {a.id for a in _ancestors(prev, by_id)}
    for anc in _ancestors(node, by_id):          # nearest first
        if anc.id in around_prev:
            return True                          # both inside it: siblings in order, as before
        if anc.after is not None:
            return False                         # the previous leaf is outside it: its `after` rules
    return True


def _implicit(node, by_id, order: list) -> list[str]:
    """Ids this leaf needs FINISHED (done, blocked or cancelled)."""
    ids: list[str] = []
    pos = next((k for k, n in enumerate(order) if n.id == node.id), None)
    if _waits_for_previous(node, by_id, order, pos):
        ids.append(order[pos - 1].id)
    if (node.reference or "").strip() and pos:
        ids.extend(n.id for n in order[:pos] if n.makes_reference and n.id != node.id)
    if node.fix_for:
        # Every other leaf under its milestone — but not the milestone's other fix tasks: two of
        # them (a reopened one beside a newer one) would each wait for the other, and neither
        # could ever start. Between themselves they go in tree order, one at a time (runs_alone).
        # Nor an unstated leaf AFTER it in tree order (a task written under the milestone once the
        # fix task was there): that one already waits behind the fix task, and the two would wait
        # for each other.
        later = {n.id: k for k, n in enumerate(order) if pos is not None and k > pos}
        for i in _leaves_under(node.fix_for, by_id):
            other = by_id.get(i)
            if i == node.id or getattr(other, "fix_for", "") == node.fix_for:
                continue
            if i in later and _waits_for_previous(other, by_id, order, later[i]):
                continue
            ids.append(i)
    return list(dict.fromkeys(ids))


def runs_alone(node) -> bool:
    """An engine-added fix task: judged with its milestone, so nothing runs beside it."""
    return bool(getattr(node, "fix_for", ""))


def ready_leaves(nodes, *, phases: bool = False, out=()) -> list:
    """The todo leaves that may start now, in tree order.

    `out`: ids launched and not settled yet — running, whatever their status still says (a pool
    marks a leaf in progress only once its task runs). They are never ready, and they count as
    unfinished. `phases`: phase stops are armed — see `_phase_gate`."""
    try:
        launched = set(out or ())
        by_id = _by_id(nodes)
        order = tree_order(nodes)
        ready = []
        for leaf in order:
            if leaf.status != "todo" or leaf.id in launched:
                continue
            if any(by_id[i].status not in _SATISFIED for i in _explicit(leaf, by_id)):
                continue
            if any(by_id[i].status not in _FINISHED or i in launched
                   for i in _implicit(leaf, by_id, order) if i in by_id):
                continue
            ready.append(leaf)
        return _phase_gate(ready, order, by_id, launched) if phases else ready
    except Exception:
        return []


def phase_id(node, by_id) -> str:
    """The top-level node a leaf sits under — its phase (a top-level leaf is its own)."""
    anc = _ancestors(node, by_id)
    return anc[-1].id if anc else node.id


def _phase_gate(ready: list, order: list, by_id, launched: set) -> list:
    """Phase stops armed: only the earliest top-level phase that still has an unfinished leaf may
    start leaves — a stop between phases must find the phase before it finished, and the next one
    untouched. While that phase has a leaf running, nothing of a later one starts. When it has none
    running and none ready, it can only go on once something outside it has (its own waits say
    so): holding the rest back would wait for ever, so the next phase that can go, goes."""
    groups: dict[str, list] = {}
    for leaf in order:
        groups.setdefault(phase_id(leaf, by_id), []).append(leaf)
    for pid, leaves in groups.items():
        unfinished = [n for n in leaves if n.status not in _FINISHED or n.id in launched]
        if not unfinished:
            continue
        mine = [n for n in ready if phase_id(n, by_id) == pid]
        if mine:
            return mine
        if any(n.status == "in_progress" or n.id in launched for n in unfinished):
            return []
    return []


def waiting(nodes) -> dict[str, list[str]]:
    """Todo leaf id → the explicit prerequisites (own or an ancestor's) that are not settled. Asked
    when nothing is ready: it names why the walk could not go on."""
    try:
        by_id = _by_id(nodes)
        out: dict[str, list[str]] = {}
        for leaf in tree_order(nodes):
            if leaf.status != "todo":
                continue
            missing = [i for i in _explicit(leaf, by_id) if by_id[i].status not in _SATISFIED]
            if missing:
                out[leaf.id] = missing
        return out
    except Exception:
        return {}


def _edges(nodes) -> dict[str, set[str]]:
    """Leaf id → the leaf ids it waits for, explicit and implicit (a container expands to its
    leaves)."""
    by_id = _by_id(nodes)
    order = tree_order(nodes)
    edges: dict[str, set[str]] = {}
    for leaf in order:
        dst: set[str] = set()
        for i in _explicit(leaf, by_id) + _implicit(leaf, by_id, order):
            dst.update(_leaves_under(i, by_id) or [i])
        dst.discard(leaf.id)
        edges[leaf.id] = dst
    return edges


def _reach(start: str, edges) -> set[str]:
    seen: set[str] = set()
    stack = list(edges.get(start, ()))
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(edges.get(cur, ()))
    return seen


def has_parallel(nodes) -> bool:
    """Two todo leaves, neither a fix task, neither waiting for the other (directly or through the
    chain). False when anything is unclear."""
    try:
        edges = _edges(nodes)
        todo = [n.id for n in tree_order(nodes) if n.status == "todo" and not runs_alone(n)]
        reach = {i: _reach(i, edges) for i in todo}
        for k, a in enumerate(todo):
            for b in todo[k + 1:]:
                if b not in reach[a] and a not in reach[b]:
                    return True
        return False
    except Exception:
        return False


def as_written(nodes, candidate) -> list:
    """The tree as `BlueprintStore.list_nodes` will read it once `candidate` is written: the
    candidate in place of any earlier version, every node in file-name order (a top-level task's
    place in the walk is its id's), the candidate appended to its parent's children when it is
    new there (`write_node`), and children reconciled from parent pointers. `nodes` are left as
    they are."""
    from dataclasses import replace
    tree = [replace(n, children=list(n.children or [])) for n in nodes if n.id != candidate.id]
    tree.append(replace(candidate, children=list(candidate.children or [])))
    tree.sort(key=lambda n: f"{n.id}.md")
    by_id = _by_id(tree)
    for n in tree:
        p = by_id.get(n.parent) if n.parent and n.parent != n.id else None
        if p is not None and n.id not in p.children:
            p.children.append(n.id)
    return tree


def _loop_through(start: str, edges) -> list[str] | None:
    """A shortest path from `start` back to itself along `edges`, as [start, …, start], or None."""
    back: dict[str, str] = {}
    frontier = [start]
    while frontier:
        nxt = []
        for v in frontier:
            for w in sorted(edges.get(v, ())):
                if w == start:
                    chain = [v]
                    while chain[-1] != start:
                        chain.append(back[chain[-1]])
                    return [*reversed(chain), start]
                if w not in back:
                    back[w] = v
                    nxt.append(w)
        frontier = nxt
    return None


def after_problem(nodes, candidate) -> str | None:
    """Why `candidate` (the node as task_write is about to write it) cannot be written with its
    `after`, or None. Checked against the tree exactly as the store will read it after the write
    (`as_written`) — and for a cycle whatever `after` says: an unstated one waits for the task
    before it, which can close a cycle as surely as a named one. Only a cycle through the
    candidate (or a task inside it) refuses the write: every wait the write adds starts or ends
    there, and a cycle elsewhere is not this write's to answer for."""
    after = list(candidate.after or [])
    tree = as_written(nodes, candidate)
    by_id = _by_id(tree)
    candidate = by_id[candidate.id]
    if not after:
        return _cycle_problem(tree, candidate, by_id)
    unknown = [i for i in after if i not in by_id]
    if unknown:
        known = ", ".join(sorted(i for i in by_id if i != candidate.id)) or "none yet"
        return (f"`after` names task id(s) that do not exist: {', '.join(unknown)}. "
                f"The tree's ids are: {known}. Write a task before a task that waits for it.")
    if candidate.id in after:
        return "a task cannot wait for itself — leave its own id out of `after`"
    ancestors = {a.id for a in _ancestors(candidate, by_id)}
    bad = [i for i in after if i in ancestors]
    if bad:
        return (f"`after` names {', '.join(bad)}, which contains this task — it is only done when "
                "this task is, so the task would never start")
    below = set(_leaves_under(candidate.id, by_id)) | {
        n.id for n in by_id.values() if candidate.id in {a.id for a in _ancestors(n, by_id)}}
    bad = [i for i in after if i in below and i != candidate.id]
    if bad:
        return (f"`after` names {', '.join(bad)}, which is inside this task — a container cannot "
                "wait for its own tasks")
    # Waiting for a task with nothing under it whose id this task's id extends ("m1" ←
    # "m1-wp1-api") is a parent written as a wait (98947f0d): the milestone ran first, as one leaf
    # promising everything its "children" were then built to do again.
    if not candidate.parent:
        named = [i for i in after if not by_id[i].children and _id_extends(candidate.id, i)]
        if named:
            p = named[0]
            return (f"`after` names {p}, and this task's id says it is part of {p}. A task inside "
                    f"a milestone is written with `parent: \"{p}\"` — waiting for {p} makes it a "
                    "task of its own that runs first and promises the whole milestone. If it "
                    f"really needs {p} finished first, give it an id that does not start with "
                    f"\"{p}\".")
    return _cycle_problem(tree, candidate, by_id)


def _id_extends(child: str, parent: str) -> bool:
    """`child` is `parent` plus a separator and more ("m1-wp1" of "m1", "01.2" of "01") — not
    merely a longer id that starts the same way ("m10" of "m1")."""
    return (len(child) > len(parent) + 1 and child.startswith(parent)
            and child[len(parent)] in "-._/")


def _cycle_problem(tree, candidate, by_id) -> str | None:
    edges = _edges(tree)
    for start in dict.fromkeys([candidate.id, *_leaves_under(candidate.id, by_id)]):
        cyc = _loop_through(start, edges)
        if cyc:
            return ("these tasks would wait for each other: " + " → ".join(cyc) +
                    ". A task without `after` waits for the task before it; give it `after` to "
                    "say what it really needs")
    return None


def describe_wait(node, nodes, slots: int) -> str:
    """The one line task_write answers with: what this task's `after` means for when it starts."""
    try:
        by_id = _by_id(nodes)
        by_id[node.id] = node
        ids = _explicit(node, by_id)
    except Exception:
        ids = list(node.after or [])
    if node.after is None and not ids:
        return ("waits until the task before it has finished "
                "(say `after: []` if it doesn't need it)")
    if ids:
        names = ids[0] if len(ids) == 1 else ", ".join(ids[:-1]) + f" and {ids[-1]}"
        return f"starts after {names}"
    if slots > 1:
        return f"starts as soon as one of {slots} slots is free"
    return "starts right away"
