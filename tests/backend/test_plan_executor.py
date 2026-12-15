from glyph.knowledge.blueprint import BlueprintStore, TaskNode
from glyph.agent.plan_executor import execute_plan


def _store(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))
    s.write_node("s1", TaskNode(id="b", title="B", parent="root"))
    return s


async def test_runs_each_leaf_in_order_verifies_and_marks_done(tmp_path):
    s = _store(tmp_path)
    ran, statuses = [], []
    async def run_leaf(node, feedback=""): ran.append(node.id); return (f"del-{node.id}", "built")
    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked,
                             lambda nid, st: statuses.append((nid, st)))
    assert ran == ["a", "b"]                       # leaf order
    assert res["complete"] is True
    assert s.get_node("s1", "a").status == "done"
    assert s.get_node("s1", "a").delegation_id == "del-a"   # link recorded
    assert ("a", "in_progress") in statuses and ("a", "done") in statuses


async def test_retries_then_blocks_and_asks_user(tmp_path):
    s = _store(tmp_path)
    calls = {"a": 0}
    async def run_leaf(node, feedback=""):
        calls[node.id] = calls.get(node.id, 0) + 1
        return (f"del-{node.id}", "x")
    async def verify_leaf(node, result): return (node.id != "a", "galt")   # 'a' always fails
    asked = []
    async def on_blocked(node, fb): asked.append(node.id); return "skip"
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None, max_retries=2)
    assert calls["a"] == 3                          # initial + 2 retries
    assert "a" in asked                             # paused and asked the user
    assert s.get_node("s1", "a").status == "blocked"
    assert "a" in res["blocked"] and res["complete"] is False


async def test_blocked_retry_action_reruns_the_leaf(tmp_path):
    s = _store(tmp_path)
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))
    attempts = {"n": 0}
    async def run_leaf(node, feedback=""): return ("del", "x")
    async def verify_leaf(node, result):
        attempts["n"] += 1
        return (attempts["n"] >= 4, "fb")          # passes only on the 4th verify
    actions = iter(["retry", "skip"])
    async def on_blocked(node, fb): return next(actions)
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None, max_retries=2)
    assert s.get_node("s1", "a").status == "done"  # retry granted another round → passed


async def test_fix_action_marks_done_and_emits(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    from glyph.agent.plan_executor import execute_plan
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))
    async def run_leaf(node, feedback=""): return ("del", "x")
    async def verify_leaf(node, result): return (False, "fejl")   # always fails → blocked
    async def on_blocked(node, fb): return "fix"                   # user fixed it manually
    emits = []
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked,
                             lambda nid, st: emits.append((nid, st)), max_retries=0)
    assert s.get_node("s1", "a").status == "done"
    assert ("a", "done") in emits          # fix emits a done status (panel pulse)
    assert res["complete"] is True


async def test_retry_receives_verification_feedback(tmp_path):
    """On retry the contractor must receive the verifier's failure feedback — not an empty string."""
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))

    feedback_args: list[str] = []

    async def run_leaf(node, feedback=""):
        feedback_args.append(feedback)
        return ("del", "x")

    call_count = {"n": 0}

    async def verify_leaf(node, result):
        call_count["n"] += 1
        if call_count["n"] == 1:
            return (False, "testen fejlede: mangler fil foo.py")
        return (True, "")

    async def on_blocked(node, fb): return "skip"

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None, max_retries=2)

    assert len(feedback_args) == 2              # initial call + one retry
    assert feedback_args[0] == ""              # first attempt: no prior feedback
    assert "testen fejlede" in feedback_args[1]  # retry: carries the verifier's message
    assert s.get_node("s1", "a").status == "done"


async def test_on_done_called_per_completed_task(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    from glyph.agent.plan_executor import execute_plan
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))
    s.write_node("s1", TaskNode(id="b", title="B", parent="root"))
    done = []
    async def run_leaf(node, feedback=""): return ("del", "ok")
    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"
    async def on_done(node, result): done.append(node.id)
    await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None, on_done=on_done)
    assert done == ["a", "b"]


async def test_on_done_receives_leaf_result_string(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    from glyph.agent.plan_executor import execute_plan
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))
    seen = []
    async def run_leaf(node, feedback=""): return ("del", "final message from sub-agent")
    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"
    async def on_done(node, result): seen.append((node.id, result))
    await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None, on_done=on_done)
    assert seen == [("a", "final message from sub-agent")]


async def test_finishing_last_child_emits_done_for_rolled_up_parent(tmp_path):
    """When the last leaf under a parent completes, the parent (and root) roll up to done;
    execute_plan must emit a 'done' status for each rolled-up ancestor, not just the leaf."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    from glyph.agent.plan_executor import execute_plan
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["b"]))
    s.write_node("s1", TaskNode(id="b", title="B", parent="root", children=["b1", "b2"]))
    s.write_node("s1", TaskNode(id="b1", title="B1", parent="b"))
    s.write_node("s1", TaskNode(id="b2", title="B2", parent="b"))

    async def run_leaf(node, feedback=""): return (f"del-{node.id}", "ok")
    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"

    done_emits = []
    res = await execute_plan(
        s, "s1", run_leaf, verify_leaf, on_blocked,
        lambda nid, st: done_emits.append((nid, st)) if st == "done" else None)

    assert res["complete"] is True
    emitted_done_ids = {nid for nid, _ in done_emits}
    # leaves AND rolled-up ancestors reach the UI as done
    assert {"b1", "b2", "b", "root"} <= emitted_done_ids
    assert s.get_node("s1", "b").status == "done"
    assert s.get_node("s1", "root").status == "done"


async def test_stuck_leaf_blocks_without_retrying(tmp_path):
    """A run_leaf that returns a STUCK sentinel must NOT be retried — called once, node blocked."""
    from glyph import config
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    from glyph.agent.plan_executor import execute_plan

    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))

    calls = []

    async def run_leaf(node, feedback=""):
        calls.append(1)
        return "d1", config.STUCK_SENTINEL + " fast"

    async def verify_leaf(node, result):
        return (False, "stuck")

    blocked_nodes = []

    async def on_blocked(node, fb):
        blocked_nodes.append(node.id)
        return "skip"

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked,
                             lambda *a: None, max_retries=2)

    assert len(calls) == 1                        # stuck sentinel skipped the retry loop
    assert "a" in blocked_nodes                   # node was handed to on_blocked
    assert s.get_node("s1", "a").status == "blocked"
    assert res["complete"] is False


# ---------------------------------------------------------------------------
# Task 3: just-in-time maybe_decompose callback
# ---------------------------------------------------------------------------

async def test_jit_maybe_decompose_replaces_large_leaf_with_children(tmp_path):
    """When maybe_decompose returns True, execute_plan re-loops instead of running that leaf.
    The children it wrote are the first ready leaves on the next iterations, and run instead."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["large"]))
    s.write_node("s1", TaskNode(id="large", title="Large Task", parent="root"))

    # Record what actually ran
    ran = []
    decompose_calls = []

    async def run_leaf(node, feedback=""): ran.append(node.id); return (f"del-{node.id}", "done")
    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"

    # First call to maybe_decompose for 'large' → it writes two children and says True.
    # Calls for the children → False (not large).
    decomposed_ids = set()

    async def maybe_decompose(node):
        if node.id == "large" and node.id not in decomposed_ids:
            decomposed_ids.add(node.id)
            decompose_calls.append(node.id)
            s.decompose("s1", "large", [TaskNode(id="child1", title="Child 1"),
                                        TaskNode(id="child2", title="Child 2")])
            return True
        return False

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked,
                             lambda nid, st: None, maybe_decompose=maybe_decompose)

    assert "large" not in ran                   # large leaf was NOT run directly
    assert decompose_calls == ["large"]         # decompose was called exactly once
    assert ran == ["child1", "child2"]          # its children ran instead
    assert res["complete"] is True


async def test_jit_small_leaf_runs_directly_no_maybe_decompose(tmp_path):
    """A small leaf (maybe_decompose returns False) is run directly without re-looping."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["small"]))
    s.write_node("s1", TaskNode(id="small", title="Small Task", parent="root"))

    ran = []
    decompose_calls = []

    async def run_leaf(node, feedback=""): ran.append(node.id); return ("del", "done")
    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"
    async def maybe_decompose(node): decompose_calls.append(node.id); return False

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked,
                             lambda *a: None, maybe_decompose=maybe_decompose)

    assert ran == ["small"]                     # small leaf ran directly
    assert decompose_calls == ["small"]         # callback was invoked but returned False
    assert res["complete"] is True


async def test_jit_none_callback_executes_as_before(tmp_path):
    """With maybe_decompose=None (default), execute_plan runs unchanged — no decompose logic."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))
    s.write_node("s1", TaskNode(id="b", title="B", parent="root"))

    ran = []
    async def run_leaf(node, feedback=""): ran.append(node.id); return ("del", "done")
    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"

    # No maybe_decompose arg — uses default None
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None)

    assert ran == ["a", "b"]
    assert res["complete"] is True


async def test_jit_empty_split_runs_leaf_directly_no_reloop(tmp_path):
    """When maybe_decompose is called but _architect_decompose adds NO children,
    _maybe_decompose must return False so execute_plan runs the leaf directly in the
    same iteration — no wasted loop turn.

    This mirrors the fix: after marking the node auto_decomposed, we return
    bool(after.children) which is False when no children were added.
    """
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["large"]))
    s.write_node("s1", TaskNode(id="large", title="Large Task", parent="root"))

    ran = []
    decompose_calls = []

    async def run_leaf(node, feedback=""): ran.append(node.id); return (f"del-{node.id}", "done")
    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"

    decomposed_ids = set()

    async def maybe_decompose(node):
        # Simulate an architect that adds NO children (empty split).
        if node.id == "large" and node.id not in decomposed_ids:
            decomposed_ids.add(node.id)
            decompose_calls.append(node.id)
            # Do NOT add any children — mimics an empty _architect_decompose response.
            return False  # must return False so executor runs the leaf this iteration
        return False

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked,
                             lambda nid, st: None, maybe_decompose=maybe_decompose)

    # The leaf must have been executed (not skipped due to re-loop)
    assert ran == ["large"], f"leaf must run directly after empty split; ran={ran}"
    # Decompose callback was invoked exactly once (not re-tried)
    assert decompose_calls == ["large"], f"decompose called unexpectedly: {decompose_calls}"
    assert res["complete"] is True


# ---------------------------------------------------------------------------
# Task 3: graceful escalation — one attempt on the escalation model
# ---------------------------------------------------------------------------

async def test_escalation_attempt_succeeds_after_normal_failures(tmp_path):
    """After 1 + max_retries normal attempts all fail, ONE escalation attempt (escalate=True)
    is made. If it succeeds verification, the node is marked done."""
    from glyph import config
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode

    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))

    escalate_calls = []
    normal_calls = []

    async def run_leaf(node, feedback="", escalate=False):
        if escalate:
            escalate_calls.append(node.id)
            return ("del-esc", "escalated-result")
        normal_calls.append(node.id)
        return ("del-norm", "normal-result")

    async def verify_leaf(node, result):
        # Only approve the escalated result
        return (result == "escalated-result", "normal failed")

    async def on_blocked(node, fb): return "skip"

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked,
                             lambda *a: None, max_retries=2, escalate=True)

    # Normal attempts: 1 initial + 2 retries = 3
    assert len(normal_calls) == 3
    # Escalation attempt: exactly 1
    assert escalate_calls == ["a"]
    # Node approved via escalation → done
    assert s.get_node("s1", "a").status == "done"
    assert res["complete"] is True


async def test_escalation_attempt_still_fails_node_is_blocked(tmp_path):
    """After normal attempts fail AND the escalation attempt also fails, node is blocked."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode

    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))

    escalate_calls = []

    async def run_leaf(node, feedback="", escalate=False):
        if escalate:
            escalate_calls.append(node.id)
        return ("del", "bad-result")

    async def verify_leaf(node, result): return (False, "still wrong")

    blocked_nodes = []
    async def on_blocked(node, fb): blocked_nodes.append(node.id); return "skip"

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked,
                             lambda *a: None, max_retries=1, escalate=True)

    # Exactly 1 escalation attempt
    assert escalate_calls == ["a"]
    # Node is blocked (not done)
    assert s.get_node("s1", "a").status == "blocked"
    assert "a" in blocked_nodes
    assert res["complete"] is False


async def test_no_escalation_when_escalate_false(tmp_path):
    """With escalate=False (default), run_leaf is NEVER called with escalate=True.
    Behavior is byte-identical to the old code: 1 + max_retries calls, then blocked."""
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode

    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))

    escalate_seen = []
    total_calls = []

    async def run_leaf(node, feedback="", escalate=False):
        total_calls.append(escalate)
        if escalate:
            escalate_seen.append(True)
        return ("del", "bad")

    async def verify_leaf(node, result): return (False, "nope")

    async def on_blocked(node, fb): return "skip"

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked,
                             lambda *a: None, max_retries=2, escalate=False)

    # No escalation calls
    assert escalate_seen == []
    # Exactly 1 + 2 = 3 calls total (all with escalate=False)
    assert len(total_calls) == 3
    assert all(e is False for e in total_calls)
    assert s.get_node("s1", "a").status == "blocked"
    assert res["complete"] is False


async def test_escalation_stuck_sentinel_blocks_without_verify(tmp_path):
    """If the escalation run_leaf returns STUCK_SENTINEL, node is blocked without calling verify."""
    from glyph import config
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode

    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))

    verify_calls = []

    async def run_leaf(node, feedback="", escalate=False):
        if escalate:
            return ("del", config.STUCK_SENTINEL + " escalation stuck")
        return ("del", "bad")

    async def verify_leaf(node, result):
        if result and result.startswith(config.STUCK_SENTINEL):
            verify_calls.append("sentinel-verify-should-not-happen")
        return (False, "nope")

    async def on_blocked(node, fb): return "skip"

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked,
                             lambda *a: None, max_retries=0, escalate=True)

    # verify_leaf should NOT be called after STUCK_SENTINEL
    assert verify_calls == []
    assert s.get_node("s1", "a").status == "blocked"


# ---------------------------------------------------------------------------
# Bucket 1a in-run: stop retrying when an attempt leaves the tree unchanged
# ---------------------------------------------------------------------------

async def test_retry_stops_when_tree_unchanged(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))

    calls = {"n": 0}
    async def run_leaf(node, feedback=""): calls["n"] += 1; return ("del", "x")
    async def verify_leaf(node, result): return (False, "no")     # always fails
    async def on_blocked(node, fb): return "skip"
    async def tree_probe(): return "SAME"                          # tree never changes

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             max_retries=2, tree_probe=tree_probe)
    # initial attempt + exactly ONE retry (which changed nothing) → guard breaks before retry #2.
    assert calls["n"] == 2
    assert s.get_node("s1", "a").status == "blocked"
    assert res["complete"] is False


async def test_retry_continues_when_tree_changes(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))

    calls = {"n": 0}
    snaps = iter(["s0", "s1", "s2", "s3", "s4", "s5"])
    async def run_leaf(node, feedback=""): calls["n"] += 1; return ("del", "x")
    async def verify_leaf(node, result): return (False, "no")     # always fails
    async def on_blocked(node, fb): return "skip"
    async def tree_probe(): return next(snaps)                    # distinct every probe → tree changed

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             max_retries=2, tree_probe=tree_probe)
    # each retry changed the tree → full 1 + max_retries attempts, exactly as today.
    assert calls["n"] == 3


async def test_none_tree_probe_is_todays_behaviour(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))

    calls = {"n": 0}
    async def run_leaf(node, feedback=""): calls["n"] += 1; return ("del", "x")
    async def verify_leaf(node, result): return (False, "no")
    async def on_blocked(node, fb): return "skip"

    await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                       max_retries=2)                             # tree_probe defaults to None
    assert calls["n"] == 3                                        # byte-identical to today


async def test_leaf_done_captures_truncated_result_and_files(tmp_path):
    import asyncio, subprocess, shutil
    import pytest
    if shutil.which("git") is None:
        pytest.skip("git not available")
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, truncate_result
    from glyph.agent.dev_env import commit_files
    from glyph.agent.plan_executor import execute_plan

    # real repo with a baseline commit
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "t@e.com"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=tmp_path, check=True)
    (tmp_path / "seed.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=tmp_path, check=True)

    s = BlueprintStore(str(tmp_path / ".glyph"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="root"))

    long_msg = "Implemented feature X and wired it up. " * 20   # > 300 chars

    async def raw(cmd):
        proc = await asyncio.create_subprocess_shell(
            cmd, cwd=str(tmp_path),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await proc.communicate()
        return proc.returncode, out.decode(errors="replace")

    async def run_leaf(node, feedback=""): return ("del", long_msg)
    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"

    async def on_done(node, result):
        # mirrors engine._on_done: the sub-agent produced a file → commit it, then capture.
        (tmp_path / f"{node.id}.py").write_text("print('hi')\n", encoding="utf-8")
        _, before = await raw("git rev-parse HEAD")
        before = before.strip()
        await raw("git add -A")
        await raw('git commit -q -m "a A"')
        node.result = truncate_result(result)
        node.result_files = await commit_files(str(tmp_path), run_command=raw, since=before)
        s.write_node("s1", node)

    await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None, on_done=on_done)

    reloaded = BlueprintStore(str(tmp_path / ".glyph")).get_node("s1", "a")
    assert reloaded.result.startswith("Implemented feature X")
    assert len(reloaded.result) <= 300                 # truncated
    assert "a.py" in reloaded.result_files             # this leaf's commit


async def test_leaf_that_decomposes_itself_is_not_marked_done_before_its_children_run(tmp_path):
    """A leaf may split itself while it runs (task_decompose). It is a container then, and a
    container that claims 'done' before its children have run makes the plan report work that
    nobody did — the rollup only moves toward done, so nothing later corrects it."""
    s = _store(tmp_path)
    ran, statuses = [], []

    async def run_leaf(node, feedback=""):
        ran.append(node.id)
        if node.id == "a":                      # 'a' turns out to be too big and splits itself
            s.decompose("s1", "a", [TaskNode(id="a1", title="A1"), TaskNode(id="a2", title="A2")])
        return (f"del-{node.id}", "built")

    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked,
                             lambda nid, st: statuses.append((nid, st)))

    assert ran == ["a", "a1", "a2", "b"]        # the children actually ran
    order = [n for n, st in statuses if st == "done"]
    assert order.index("a") > order.index("a1") and order.index("a") > order.index("a2")
    assert s.get_node("s1", "a").status == "done"   # rolled up once the children finished
    assert res["complete"] is True


async def test_fix_action_on_a_leaf_that_decomposed_itself_does_not_mark_the_container_done(tmp_path):
    """Same rule on the manual-fix path: 'I fixed it myself' settles the leaf's own work, not the
    work of children it spawned while it ran."""
    s = _store(tmp_path)
    ran, statuses = [], []

    async def run_leaf(node, feedback=""):
        ran.append(node.id)
        if node.id == "a" and s.get_node("s1", "a").children == []:
            s.decompose("s1", "a", [TaskNode(id="a1", title="A1")])
        return ("del", "x")

    async def verify_leaf(node, result): return (node.id != "a", "galt")   # 'a' never verifies
    async def on_blocked(node, fb): return "fix"

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked,
                             lambda nid, st: statuses.append((nid, st)), max_retries=0)

    assert "a1" in ran                          # the child was not skipped over
    order = [n for n, st in statuses if st == "done"]
    assert order.index("a") > order.index("a1")
    assert s.get_node("s1", "a").status == "done"


async def test_pausing_lets_the_running_task_finish_first(tmp_path):
    """A pause has to land on a task boundary. Stopping inside a leaf would throw away whatever the
    sub-agent had built and leave the tree claiming `in_progress` for work nobody finished — so the
    question is asked between leaves, never during one."""
    s = _store(tmp_path)
    ran, armed = [], {"yes": False}

    async def run_leaf(node, feedback=""):
        ran.append(node.id)
        armed["yes"] = True          # the person presses it while THIS leaf is running
        return (f"del-{node.id}", "built")

    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             should_pause=lambda: armed["yes"])

    assert ran == ["a"]                                  # 'a' finished; 'b' never started
    assert s.get_node("s1", "a").status == "done"        # and it was marked done, not abandoned
    assert s.get_node("s1", "b").status == "todo"        # still waiting, resumable
    assert res["paused"] is True and res["complete"] is False


async def test_a_plan_that_finishes_is_not_reported_as_paused(tmp_path):
    s = _store(tmp_path)
    async def run_leaf(node, feedback=""): return ("d", "built")
    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             should_pause=lambda: False)
    assert res["complete"] is True and res["paused"] is False


async def test_a_paused_plan_resumes_from_the_next_task(tmp_path):
    """Resuming is just running the session again: the tree is on disk, so the same `next_leaf`
    walk continues where it stopped. Nothing re-runs the task that already finished."""
    s = _store(tmp_path)
    ran, armed = [], {"yes": True}

    async def run_leaf(node, feedback=""): ran.append(node.id); return ("d", "built")
    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"

    first = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                               should_pause=lambda: armed["yes"] and bool(ran))
    assert ran == ["a"] and first["paused"] is True

    armed["yes"] = False                                  # the person continues
    second = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                                should_pause=lambda: armed["yes"])
    assert ran == ["a", "b"]                              # 'a' was NOT run again
    assert second["complete"] is True and second["paused"] is False


# --- a leaf that outgrows its window has to land somewhere ---------------------------------------

async def _split_once(tmp_path, on_over_context):
    """Leaf 'a' reports it outgrew its context on its first attempt, then succeeds if it is re-run."""
    from glyph import config
    s = _store(tmp_path)
    seen = {"a": 0}

    async def run_leaf(node, feedback="", escalate=False):
        seen[node.id] = seen.get(node.id, 0) + 1
        if node.id == "a" and seen["a"] == 1:
            return (f"del-{node.id}", f"{config.SPLIT_SENTINEL} context budget reached")
        return (f"del-{node.id}", "built")

    async def verify_leaf(node, result):
        return (not result.startswith(config.SPLIT_SENTINEL), result)

    async def on_blocked(node, fb):
        return "skip"

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             on_over_context=on_over_context)
    return s, res


async def test_a_split_with_no_decomposer_blocks_the_task(tmp_path):
    """What a real run did overnight. The leaf split, `on_over_context` was None because
    `large_model_mode` was on, and the executor's `on_over_context is not None` short-circuited
    straight to the blocked path — with 25 tasks still todo behind it. This pins the shape of the
    failure so the engine-side predicate that prevents it has something to be measured against."""
    s, res = await _split_once(tmp_path, None)

    assert s.get_node("s1", "a").status == "blocked"
    assert s.get_node("s1", "a").children == [], "it blocked without ever being broken down"
    assert "a" in res["blocked"]


async def test_a_split_that_is_decomposed_carries_on(tmp_path):
    """With a decomposer wired, the same split becomes children that run — the task goes back to
    todo and the walk reaches them."""
    decomposed = []

    async def on_over_context(node):
        decomposed.append(node.id)
        return True                      # children added

    s, res = await _split_once(tmp_path, on_over_context)

    assert decomposed == ["a"]
    assert s.get_node("s1", "a").status == "done", "re-run after the split, then verified"
    assert res["complete"] is True and res["blocked"] == []


# ── Stop: the walk ends at a task boundary, and nothing is put to anyone on the way out ──

async def test_a_stop_during_the_rescue_check_puts_the_task_back_in_line(tmp_path):
    s = _store(tmp_path)
    stop = [False]
    asked, coordinated = [], []
    async def run_leaf(node, feedback=""): return ("del", "x")
    async def verify_leaf(node, result): return (False, "not yet")
    async def machine_check(node):
        stop[0] = True
        return False
    async def on_blocked(node, fb): asked.append(node.id); return "skip"
    async def coordinate(node, outcome, detail): coordinated.append(outcome); return False
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None, max_retries=0,
                             machine_check=machine_check, coordinate=coordinate, should_stop=lambda: stop[0])
    assert s.get_node("s1", "a").status == "todo"
    assert asked == [] and coordinated == []
    assert res["stopped"] is True and s.get_node("s1", "b").status == "todo"


async def test_a_stop_during_a_split_puts_the_task_back_in_line(tmp_path):
    from glyph import config
    s = _store(tmp_path)
    stop = [False]
    asked = []
    async def run_leaf(node, feedback=""): return ("del", config.SPLIT_SENTINEL + " too big")
    async def verify_leaf(node, result): return (True, "")
    async def on_over_context(node):
        stop[0] = True
        return False                                  # the split found nothing
    async def on_blocked(node, fb): asked.append(node.id); return "skip"
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             on_over_context=on_over_context, should_stop=lambda: stop[0])
    assert s.get_node("s1", "a").status == "todo" and asked == [] and res["stopped"] is True


async def test_work_verified_as_the_stop_landed_is_kept(tmp_path):
    s = _store(tmp_path)
    stop = [False]
    finished, coordinated = [], []
    async def run_leaf(node, feedback=""): return ("del", "built")
    async def verify_leaf(node, result):
        stop[0] = True
        return (True, "")
    async def on_blocked(node, fb): return "skip"
    async def on_done(node, result): finished.append(node.id)
    async def coordinate(node, outcome, detail): coordinated.append(outcome); return False
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             on_done=on_done, coordinate=coordinate, should_stop=lambda: stop[0])
    assert s.get_node("s1", "a").status == "done" and finished == ["a"]
    assert coordinated == []                          # nobody comments after a Stop
    assert s.get_node("s1", "b").status == "todo" and res["stopped"] is True


async def test_a_stop_while_the_tree_is_snapshotted_starts_no_retry(tmp_path):
    s = _store(tmp_path)
    stop = [False]
    runs = []
    async def run_leaf(node, feedback=""): runs.append(node.id); return ("del", "x")
    async def verify_leaf(node, result): return (False, "no")
    async def tree_probe():
        stop[0] = True
        return "snap"
    async def on_blocked(node, fb): return "skip"
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None, max_retries=2,
                             tree_probe=tree_probe, should_stop=lambda: stop[0])
    assert runs == ["a"] and res["stopped"] is True and s.get_node("s1", "a").status == "todo"


async def test_a_stop_while_the_lead_comments_on_a_split_starts_no_rescue(tmp_path):
    from glyph import config
    s = _store(tmp_path)
    stop = [False]
    rescued = []
    async def run_leaf(node, feedback=""): return ("del", config.SPLIT_SENTINEL + " too big")
    async def verify_leaf(node, result): return (True, "")
    async def on_over_context(node): return False
    async def coordinate(node, outcome, detail):
        stop[0] = True
        return False
    async def machine_check(node): rescued.append(node.id); return True
    async def on_blocked(node, fb): return "skip"
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             on_over_context=on_over_context, coordinate=coordinate, machine_check=machine_check,
                             should_stop=lambda: stop[0])
    assert rescued == [] and s.get_node("s1", "a").status == "todo" and res["stopped"] is True


async def test_a_coordinator_that_halts_on_a_block_halts_after_the_block_is_recorded(tmp_path):
    # The coordinator may halt on a repeated failure; halting there used to end the walk before
    # on_blocked, so the block left no card, no reason and no milestone hand-over.
    s = _store(tmp_path)
    order = []
    async def run_leaf(node, feedback=""): return ("del", "x")
    async def verify_leaf(node, result): return (False, "still wrong")
    async def on_blocked(node, fb): order.append(("recorded", node.id, fb)); return "skip"
    async def coordinate(node, outcome, detail):
        order.append(("coordinator", node.id, outcome))
        return outcome == "blocked"
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None, max_retries=0,
                             coordinate=coordinate)
    assert order == [("recorded", "a", "still wrong"), ("coordinator", "a", "blocked")]
    assert res["halted"] is True and res["blocked"] == ["a"]
    assert s.get_node("s1", "a").status == "blocked"


async def test_a_halt_while_a_task_is_being_split_still_settles_that_task(tmp_path):
    # The coordinator may halt on a repeated split that produced nothing. Breaking out there left the
    # task in_progress: the next run promoted it to done on an older attempt's passing checks, and a
    # milestone's last-round fix task was never handed over.
    from glyph import config
    s = _store(tmp_path)
    order = []
    async def run_leaf(node, feedback=""): return ("del", config.SPLIT_SENTINEL + " too big")
    async def verify_leaf(node, result): return (True, "")
    async def on_over_context(node): return False        # the split found nothing
    async def on_blocked(node, fb): order.append(("recorded", node.id, fb)); return "skip"
    async def coordinate(node, outcome, detail):
        order.append(("coordinator", node.id, outcome))
        return outcome == "split"
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             on_over_context=on_over_context, coordinate=coordinate)
    assert order == [("coordinator", "a", "split"),
                     ("recorded", "a", config.SPLIT_SENTINEL + " too big")]
    assert res["halted"] is True and res["blocked"] == ["a"]
    assert s.get_node("s1", "a").status == "blocked"


async def test_a_halt_while_a_task_is_being_split_keeps_a_rescue(tmp_path):
    from glyph import config
    s = _store(tmp_path)
    async def run_leaf(node, feedback=""): return ("del", config.SPLIT_SENTINEL + " too big")
    async def verify_leaf(node, result): return (True, "")
    async def on_over_context(node): return False
    async def on_blocked(node, fb): return "skip"
    async def machine_check(node): return True           # its acceptance passed after all
    async def coordinate(node, outcome, detail): return outcome == "split"
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             on_over_context=on_over_context, machine_check=machine_check, coordinate=coordinate)
    assert res["halted"] is True and s.get_node("s1", "a").status == "done"


async def test_a_fix_task_then_a_task_written_after_it_both_run_in_order(tmp_path):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="m", title="M", children=["a", "m-fix-1", "b"]))
    s.write_node("s1", TaskNode(id="a", title="A", parent="m", status="done"))
    s.write_node("s1", TaskNode(id="m-fix-1", title="Fix", parent="m", fix_for="m"))
    s.write_node("s1", TaskNode(id="b", title="B", parent="m"))
    ran = []

    async def run_leaf(node, feedback=""): ran.append(node.id); return (f"del-{node.id}", "done")
    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"

    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda nid, st: None)
    assert ran == ["m-fix-1", "b"]
    assert res["complete"] is True and res["waiting"] == {}


async def test_a_message_turn_that_stops_the_plan_ends_the_walk_before_the_next_task(tmp_path):
    s = _store(tmp_path)
    ran = []
    async def run_leaf(node, feedback=""): ran.append(node.id); return ("d", "x")
    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"
    calls = {"n": 0}
    async def on_message():
        calls["n"] += 1
        return calls["n"] == 2                       # the boundary after the first task
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             on_message=on_message)
    assert ran == ["a"] and res["halted"] is True
    assert s.get_node("s1", "b").status == "todo"


async def test_a_split_that_worked_is_a_boundary_too(tmp_path):
    from glyph import config
    s = _store(tmp_path)
    seen = []
    async def run_leaf(node, feedback=""):
        return ("d", config.SPLIT_SENTINEL + " too big") if node.id == "a" else ("d", "built")
    async def verify_leaf(node, result): return (True, "")
    async def on_over_context(node):
        s.decompose("s1", node.id, [TaskNode(id="a1", title="A one"), TaskNode(id="a2", title="A two")])
        return True
    async def on_blocked(node, fb): return "skip"
    async def coordinate(node, outcome, detail):
        seen.append((node.id, outcome, detail))
        return False
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             on_over_context=on_over_context, coordinate=coordinate)
    assert seen[0] == ("a", "split", "split into a1 (A one), a2 (A two)")
    assert res["complete"] is True


async def test_a_split_whose_boundary_stops_the_plan_ends_the_walk(tmp_path):
    from glyph import config
    s = _store(tmp_path)
    ran = []
    async def run_leaf(node, feedback=""):
        ran.append(node.id)
        return ("d", config.SPLIT_SENTINEL + " too big") if node.id == "a" else ("d", "built")
    async def verify_leaf(node, result): return (True, "")
    async def on_over_context(node):
        s.decompose("s1", node.id, [TaskNode(id="a1", title="A one")])
        return True
    async def on_blocked(node, fb): return "skip"
    async def coordinate(node, outcome, detail): return outcome == "split"
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             on_over_context=on_over_context, coordinate=coordinate)
    assert ran == ["a"] and res["halted"] is True
    assert s.get_node("s1", "a1").status == "todo"


async def test_the_blocked_list_says_what_is_blocked_at_the_end(tmp_path):
    s = _store(tmp_path)
    async def run_leaf(node, feedback=""): return ("d", "x")
    async def verify_leaf(node, result): return (node.id != "a", "no")
    async def on_blocked(node, fb): return "skip"
    async def coordinate(node, outcome, detail):
        if node.id == "b" and outcome == "done":
            s.set_status("s1", "a", "cancelled")     # settled after its block, at a later boundary
        return False
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             max_retries=0, coordinate=coordinate)
    assert res["blocked"] == [] and res["complete"] is True


async def test_work_the_last_boundary_adds_is_run(tmp_path):
    # The last boundary (after the walk found nothing left to run) is a coordinator turn with live
    # tools: a task it adds there runs in this walk, not never.
    s = _store(tmp_path)
    ran = []
    async def run_leaf(node, feedback=""): ran.append(node.id); return ("d", "x")
    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"
    async def on_message():
        if s.is_complete("s1") and s.get_node("s1", "c") is None:
            s.write_node("s1", TaskNode(id="c", title="C", parent="root"))
            root = s.get_node("s1", "root")
            root.children = ["a", "b", "c"]
            s.write_node("s1", root)
        return False
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             on_message=on_message)
    assert ran == ["a", "b", "c"] and res["complete"] is True and res["done"] == ["a", "b", "c"]


async def test_a_halt_at_the_last_boundary_is_a_halt(tmp_path):
    s = _store(tmp_path)
    async def run_leaf(node, feedback=""): return ("d", "x")
    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"
    async def on_message(): return s.is_complete("s1")
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             on_message=on_message)
    assert res["halted"] is True


async def test_the_last_boundary_cannot_keep_the_walk_going_for_ever(tmp_path):
    # Re-entering is bounded by the walk's own guard: a boundary that always revives work ends.
    s = _store(tmp_path)
    runs = {"n": 0}
    async def run_leaf(node, feedback=""): runs["n"] += 1; return ("d", "x")
    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"
    async def on_message():
        if s.is_complete("s1"):
            s.set_status("s1", "a", "todo")
        return False
    await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                       on_message=on_message)
    assert runs["n"] <= 1001


async def test_a_stop_at_the_last_boundary_after_a_pause_leaves_it_a_pause(tmp_path):
    # The walk had already paused: the last boundary's stop cannot stop anything more, and two
    # endings said at once would contradict each other. The pause is what ended the walk.
    s = _store(tmp_path)
    async def run_leaf(node, feedback=""): return ("d", "x")
    async def verify_leaf(node, result): return (True, "")
    async def on_blocked(node, fb): return "skip"
    paused = {"n": 0}
    def should_pause():
        paused["n"] += 1
        return paused["n"] > 1                       # after the first task
    calls = {"n": 0}
    async def on_message():
        calls["n"] += 1
        return calls["n"] == 3                       # the last boundary, after the pause
    res = await execute_plan(s, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                             on_message=on_message, should_pause=should_pause)
    assert calls["n"] == 3
    assert res["paused"] is True and res["halted"] is False


# ── final review M8: the seam pins the old narrator tests held ────────────────────────────────────

def _abc(tmp_path):
    s = BlueprintStore(str(tmp_path / "p"))
    s.write_node("s1", TaskNode(id="root", title="root", children=["a", "b", "c"]))
    for i in ("a", "b", "c"):
        s.write_node("s1", TaskNode(id=i, title=f"Task {i}", parent="root"))
    return s


async def _walk_abc(store, coordinate, *, fail=()):
    async def run_leaf(node, feedback="", escalate=False):
        return (f"d-{node.id}", "built")

    async def verify_leaf(node, result):
        return (node.id not in fail, "no")

    async def on_blocked(node, fb):
        return "skip"

    return await execute_plan(store, "s1", run_leaf, verify_leaf, on_blocked, lambda *a: None,
                              max_retries=0, coordinate=coordinate)


async def test_the_walk_reports_every_boundary(tmp_path):
    seen = []

    async def coordinate(node, outcome, detail):
        seen.append((node.id, outcome))
        return False

    await _walk_abc(_abc(tmp_path), coordinate, fail=("b",))
    assert seen == [("a", "done"), ("b", "blocked"), ("c", "done")]


async def test_a_coordinate_hook_that_raises_does_not_break_the_plan(tmp_path):
    calls = []

    async def coordinate(node, outcome, detail):
        calls.append(node.id)
        raise RuntimeError("the coordinator fell over")

    s = _abc(tmp_path)
    res = await _walk_abc(s, coordinate)
    assert res["complete"] is True and not res.get("halted"), "the work finishes regardless"
    assert calls == ["a", "b", "c"]
    assert all(s.get_node("s1", i).status == "done" for i in ("a", "b", "c"))
