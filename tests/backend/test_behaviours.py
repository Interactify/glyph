"""Every nudge has a name, and says it.

The loop's judgement lives in the rules it adds to a conversation — each one exists because a model
failed a certain way. Until now they were `messages.append({"role": "user", …})` calls nobody could
list, see speak, or price. This file holds the catalogue to the loop: every rule is a named entry,
every model-facing one goes through `speak()` (which tags it and says so), and a static read of
`loop.py` proves no untagged nudge is left.
"""
import ast
import json
import re
from pathlib import Path

import pytest

from glyph.agent import events as ev
from glyph.agent.behaviours import (
    CATALOGUE, HOOKS, REPEAT_SKIP, Behaviour, bundle_for, speak, spoke, tagged_task,
)
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import run_agent
from glyph.builtin.tools import FilesTool
from glyph.tools.base import ToolRegistry

ROOT = Path(__file__).resolve().parents[2]
LOOP = ROOT / "backend" / "glyph" / "agent" / "loop.py"
ENGINE = ROOT / "backend" / "glyph" / "agent" / "engine.py"
BEHAVIOURS = ROOT / "backend" / "glyph" / "agent" / "behaviours.py"


# ── speak() ──────────────────────────────────────────────────────────────────────────────────────

def test_speak_tags_the_text_with_the_name_and_says_so():
    messages, out = [], []
    speak(messages, "read_loop", "Stop repeating.", out.append)
    assert messages == [{"role": "user", "content": "[Glyph · read_loop]\nStop repeating."}]
    assert len(out) == 1 and out[0].type == "behaviour_spoke"
    assert out[0].name == "read_loop"
    assert out[0].tokens == len(messages[0]["content"]) // 4


def test_speak_refuses_a_name_the_catalogue_does_not_have():
    messages, out = [], []
    with pytest.raises(KeyError):
        speak(messages, "no_such_behaviour", "hello", out.append)
    assert messages == [] and out == []          # refused before anything was said


def test_tagged_task_tags_a_next_runs_task_and_says_so():
    out = []
    task = tagged_task("plan_missing", "Write the tree.", out.append)
    assert task == "[Glyph · plan_missing]\nWrite the tree."
    assert [(e.type, e.name, e.tokens) for e in out] == [
        ("behaviour_spoke", "plan_missing", len(task) // 4)]
    with pytest.raises(KeyError):
        tagged_task("no_such_behaviour", "hello", out.append)
    assert len(out) == 1                          # refused before anything was said


def test_bundle_for_is_the_one_place_the_tier_becomes_a_bundle():
    assert bundle_for(True) == "large" and bundle_for(False) == "small"
    # nothing else in the backend works the bundle out from the tier on its own
    derived = [str(p.relative_to(ROOT)) for p in (ROOT / "backend" / "glyph").rglob("*.py")
               if p != BEHAVIOURS and re.search(r'"large" if|else "small"|"small" if|else "large"',
                                                p.read_text())]
    assert derived == [], f"derive the bundle with bundle_for(): {derived}"


def test_spoke_records_a_behaviour_that_adds_no_message():
    out = []
    spoke("compaction", out.append)
    assert [(e.type, e.name, e.tokens) for e in out] == [("behaviour_spoke", "compaction", 0)]
    with pytest.raises(KeyError):
        spoke("no_such_behaviour", out.append)


# ── the catalogue ────────────────────────────────────────────────────────────────────────────────

_NAMED_IN_THE_BRIEF = {
    "read_loop", "no_final_answer", "claimed_without_tool", "cut_off",
    "verify_rejected_retry", "verify_rejected",
    "repeat_soft", "repeat_skip", "no_progress", "deliberating",
    "quiet_stretch", "over_budget", "compaction",
    # said by the engine, between runs, as the next run's task
    "scope_incomplete", "engine_language", "usertest_coverage", "plan_missing",
    "components_missing", "plan_review_rejected", "leaf_retry_feedback", "coordinator_revision",
}

#: Said by the engine between runs: each arrives as the next run's task.
_BETWEEN_RUNS = {"scope_incomplete", "engine_language", "usertest_coverage", "plan_missing",
                 "components_missing", "plan_review_rejected", "leaf_retry_feedback",
                 "coordinator_revision"}


def test_the_engines_behaviours_fire_before_a_run():
    for name in _BETWEEN_RUNS:
        assert CATALOGUE[name].hook == "before_run", name
    assert CATALOGUE["leaf_retry_feedback"].required      # a rejected verdict reaches every tier
    assert CATALOGUE["coordinator_revision"].required     # …and so does the coordinator's instruction
    assert CATALOGUE["coordinator_revision"].dynamic
    assert CATALOGUE["plan_review_rejected"].dynamic and CATALOGUE["leaf_retry_feedback"].dynamic


def test_the_removed_guessing_behaviours_are_gone():
    """Each guessed what a reply meant and pushed the model on: a trailing colon read as "stopped
    halfway", a code change with no test run read as "not done". Gone 2026-10-15."""
    for name in ("dangling_colon", "verify_yourself", "asked_permission", "said_unfinished",
                 "promised_not_done"):
        assert name not in CATALOGUE, name


def test_every_entry_is_well_formed():
    assert _NAMED_IN_THE_BRIEF <= set(CATALOGUE)
    for name, b in CATALOGUE.items():
        assert isinstance(b, Behaviour) and b.name == name
        assert re.fullmatch(r"[a-z][a-z0-9_]*", name), name
        assert b.hook in HOOKS, name
        assert b.bundles and b.bundles <= {"small", "large"}, name
        for field in (b.purpose, b.avoid_when):
            assert field.strip() and field.rstrip().endswith("."), name
            assert "\n" not in field, name
        assert b.test, f"{name} names no test that proves it fires"


def test_bundles_today_are_both_except_the_repeat_pair():
    assert CATALOGUE["repeat_soft"].bundles == {"large"}
    assert CATALOGUE["repeat_skip"].bundles == {"small"}
    assert CATALOGUE["repeat_skip"].hook == "after_tool_result"
    for name, b in CATALOGUE.items():
        if name not in ("repeat_soft", "repeat_skip"):
            assert b.bundles == {"small", "large"}, name


def _defined_tests(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    return {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def test_every_entry_names_a_test_that_exists():
    for name, b in CATALOGUE.items():
        file, _, func = b.test.partition("::")
        path = ROOT / file
        assert path.is_file(), f"{name}: {file} does not exist"
        assert func.split("[")[0] in _defined_tests(path), f"{name}: {b.test} does not exist"


# ── the loop: zero untagged nudges ───────────────────────────────────────────────────────────────

def _leading_text(node) -> str | None:
    """The first literal characters an expression produces, if it has any."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr) and node.values:
        return _leading_text(node.values[0])
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _leading_text(node.left)
    return None


def _dict_get(d: ast.Dict, key: str):
    for k, v in zip(d.keys, d.values):
        if isinstance(k, ast.Constant) and k.value == key:
            return v
    return None


def _is_user_dict(node) -> bool:
    role = _dict_get(node, "role") if isinstance(node, ast.Dict) else None
    return isinstance(role, ast.Constant) and role.value == "user"


def _not_a_behaviour(content) -> str | None:
    """Which of the four user-role shapes that are NOT behaviours this content is, or None.

    Kept narrow on purpose: a tool's answer in the Hermes text format, the person's own first turn,
    what the person typed while the run worked, and the screenshot a tool just took. Anything else in a user-role message is Glyph talking."""
    if isinstance(content, ast.Call) and isinstance(content.func, ast.Name) \
            and content.func.id == "_first_turn_content":
        return "first_turn"
    if isinstance(content, ast.Call) and isinstance(content.func, ast.Name) \
            and content.func.id == "_person_said":
        return "person_said"
    lead = _leading_text(content)
    if lead is not None and lead.startswith('<tool_response id="'):
        return "tool_response"
    if isinstance(content, ast.List) and any(
            isinstance(e, ast.Dict) and isinstance(_dict_get(e, "type"), ast.Constant)
            and _dict_get(e, "type").value == "image_url" for e in content.elts):
        return "image"
    return None


def test_no_user_role_message_in_the_loop_is_an_untagged_nudge():
    tree = ast.parse(LOOP.read_text())
    untagged = []
    kinds: dict[str, int] = {}
    for node in ast.walk(tree):
        if _is_user_dict(node):
            kind = _not_a_behaviour(_dict_get(node, "content"))
            if kind is None:
                untagged.append(node.lineno)
            else:
                kinds[kind] = kinds.get(kind, 0) + 1
    assert untagged == [], f"loop.py:{untagged} add a user-role message outside speak()"
    assert set(kinds) == {"first_turn", "tool_response", "image", "person_said"}   # all in use
    assert kinds["person_said"] == 1, "the person's mid-run words enter the loop in one place"
    # The person's first turn is said once per run, in one place. A second call site built from
    # `_first_turn_content` would be a user turn the whitelist admits by its shape alone.
    assert kinds["first_turn"] == 1, f"_first_turn_content is used {kinds['first_turn']} times"


def _is_in_result_guard(node) -> bool:
    """`result = {..., "repeated": True, ...}` / `{..., "repeated_read": True, ...}` — a guard that
    answers the model inside a tool result instead of running the call."""
    if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict)):
        return False
    for key in ("repeated", "repeated_read"):
        v = _dict_get(node.value, key)
        if isinstance(v, ast.Constant) and v.value is True:
            return True
    return False


def _spoke_name(stmt) -> str | None:
    """The behaviour a `_behave("name", …)` statement records — the loop's gate in front of
    `spoke()` — or a bare `spoke("name", …)` (the check's own fixture below)."""
    if (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
            and isinstance(stmt.value.func, ast.Name) and stmt.value.func.id in ("_behave", "spoke")
            and stmt.value.args and isinstance(stmt.value.args[0], ast.Constant)):
        return stmt.value.args[0].value
    return None


def _in_result_guards_and_their_speakers(tree) -> list[tuple[int, str | None]]:
    """Each in-result guard, with the behaviour a later `spoke(...)` in its own block names."""
    found = []
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if not isinstance(block, list):
                continue
            for i, stmt in enumerate(block):
                if _is_in_result_guard(stmt):
                    after = [_spoke_name(s) for s in block[i + 1:]]
                    found.append((stmt.lineno, next((n for n in after if n), None)))
    return found


def test_every_guard_that_answers_inside_a_tool_result_says_which_it_was():
    """Their words ride in the tool result, untagged — so `spoke()` is the only record that a
    behaviour acted. A new in-result guard that forgets it would act without a name."""
    found = _in_result_guards_and_their_speakers(ast.parse(LOOP.read_text()))
    silent = [line for line, name in found if name is None]
    assert silent == [], f"loop.py:{silent} answer inside a tool result with no spoke() after"
    assert {name for _, name in found} >= {
        "browser_failed_thrice", "find_miss_cap", "same_input_cap", "cached_repeat_read",
        "repeat_skip"}                                # the check is still looking at the real sites


def test_the_in_result_check_catches_a_guard_that_forgets_to_say_so():
    src = (
        "def f(x, emit):\n"
        "    if x:\n"
        "        result = {'ok': False, 'repeated': True, 'error': 'no'}\n"
        "        spoke('repeat_skip', emit, 1)\n"
        "    else:\n"
        "        result = {'ok': True, 'repeated_read': True, 'note': 'no'}\n")
    assert _in_result_guards_and_their_speakers(ast.parse(src)) == [(3, "repeat_skip"), (6, None)]


def test_every_message_the_loop_appends_is_a_literal_it_can_read():
    """A nudge built into a variable and appended would slip past the check above."""
    tree = ast.parse(LOOP.read_text())
    opaque = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "messages"
                and node.func.attr in ("append", "insert", "extend")):
            continue
        arg = node.args[-1]
        if node.func.attr == "extend":
            ok = (isinstance(arg, ast.BoolOp) and isinstance(arg.values[0], ast.Name)
                  and arg.values[0].id == "history")
        else:
            ok = isinstance(arg, ast.Dict) or (isinstance(arg, ast.Call)
                                               and isinstance(arg.func, ast.Name)
                                               and arg.func.id == "_assistant_message")
        if not ok:
            opaque.append(node.lineno)
    assert opaque == [], f"loop.py:{opaque} append a message the static check cannot read"


def _calls(tree, fname):
    return [n for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == fname]


def _inside(tree, node, fname) -> bool:
    """Whether `node` sits in the body of a function named `fname`."""
    for f in ast.walk(tree):
        if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and f.name == fname:
            if any(n is node for n in ast.walk(f)):
                return True
    return False


# ── the bundle gate: one place in the loop decides whether a behaviour is carried ───────────────

def test_every_speak_and_spoke_in_the_loop_goes_through_the_bundle_gate():
    """Law 8, "off means absent": a behaviour the run's bundle does not carry must not speak. The
    loop's one gate, `_behave`, returns early for those — so it is the only place the loop may
    call `speak()` or `spoke()`, and each is called there exactly once."""
    tree = ast.parse(LOOP.read_text())
    outside = [c.lineno for c in _calls(tree, "speak") + _calls(tree, "spoke")
               if not _inside(tree, c, "_behave")]
    assert outside == [], f"loop.py:{outside} speak past the bundle gate"
    assert len(_calls(tree, "speak")) == 1 and len(_calls(tree, "spoke")) == 1
    assert len(_calls(tree, "_behave")) >= 19            # the gate is what the loop's sites call


# ── the engine: a next run's task that is Glyph talking is tagged ────────────────────────────────
#
# The rule, narrow on purpose. Every `run_task(` / `run_agent(` call in engine.py is inspected, and
# its task (the first argument) must be one of:
#   - `item.text`                     the person's own words (the main run; run_task only)
#   - `subtask` / `task`              a delegated task the delegate / plan-leaf / verifier machinery
#                                     built (run_agent only) — the leaf retry's verdict is tagged
#                                     where that task is built, and checked by its own test
#   - `tagged_task("<name>", …)`      a behaviour, or a conditional choosing between such calls
# At the time of writing that is these call sites: the main run (run_task(item.text)), the scope /
# engine-language nudge (run_task(tagged_task…)), the user-test coverage nudge (run_task(
# tagged_task…)), the plan / components / plan-review nudge (run_task(tagged_task…)), the delegate
# tool's sub-agent (run_agent(subtask)), the plan leaf's sub-agent (run_agent(subtask)) and the
# independent verifier (run_agent(task)).

def _engine_task_kind(fname: str, arg) -> str | None:
    if fname == "run_task" and isinstance(arg, ast.Attribute) and arg.attr == "text" \
            and isinstance(arg.value, ast.Name) and arg.value.id == "item":
        return "person"
    if fname == "run_agent" and isinstance(arg, ast.Name) and arg.id in ("subtask", "task"):
        return "delegated"
    if isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name) and arg.func.id == "tagged_task" \
            and isinstance(arg.args[0], ast.Constant):
        return "tagged"
    if isinstance(arg, ast.IfExp) and _engine_task_kind(fname, arg.body) == "tagged" \
            and _engine_task_kind(fname, arg.orelse) == "tagged":
        return "tagged"
    return None


def test_every_task_the_engine_hands_a_run_is_the_persons_delegated_or_tagged():
    tree = ast.parse(ENGINE.read_text())
    kinds: dict[str, list[int]] = {}
    untagged = []
    for fname in ("run_task", "run_agent"):
        for call in _calls(tree, fname):
            kind = _engine_task_kind(fname, call.args[0])
            if kind is None:
                untagged.append(call.lineno)
            else:
                kinds.setdefault(kind, []).append(call.lineno)
    assert untagged == [], f"engine.py:{untagged} hand a run a task that is neither the person's, " \
                           f"a delegated one, nor tagged"
    assert (len(kinds["person"]), len(kinds["delegated"]), len(kinds["tagged"])) == (1, 3, 3), kinds


def test_the_engines_nudge_texts_reach_the_model_only_through_tagged_task():
    """Each nudge constant is used in engine.py only as the text of a `tagged_task` call — never
    appended to a task or passed on its own — and the leaf retry's words live in behaviours.py."""
    tree = ast.parse(ENGINE.read_text())
    texts = {"SCOPE_NUDGE", "ENGINE_LANGUAGE_NUDGE", "COVERAGE_NUDGE", "PLAN_NUDGE",
             "COMPONENTS_NUDGE"}
    as_text = {id(c.args[1]) for c in _calls(tree, "tagged_task") if len(c.args) > 1}
    loose = [n.lineno for n in ast.walk(tree)
             if isinstance(n, ast.Name) and n.id in texts and id(n) not in as_text]
    assert loose == [], f"engine.py:{loose} use a nudge text outside tagged_task"
    assert "PREVIOUS ATTEMPT FAILED" not in ENGINE.read_text()
    assert {c.args[0].value for c in _calls(tree, "tagged_task")} == _BETWEEN_RUNS


def test_every_speaker_in_the_loop_is_catalogued_and_every_entry_speaks():
    """The loop (through its bundle gate), the behaviours that moved onto hooks (behaviours.py) and
    the engine (the next run's task) between them say every catalogued behaviour, each by a literal
    name the catalogue has."""
    used = set()
    for path in (LOOP, BEHAVIOURS, ENGINE):
        tree = ast.parse(path.read_text())
        for call, pos in ([(c, 1) for c in _calls(tree, "speak")]
                          + [(c, 0) for c in _calls(tree, "spoke")]
                          + [(c, 0) for c in _calls(tree, "_behave")]
                          + [(c, 0) for c in _calls(tree, "tagged_task")]):
            if path == LOOP and _inside(tree, call, "_behave"):
                continue                              # the gate itself passes its caller's name on
            name = call.args[pos]
            assert isinstance(name, ast.Constant) and isinstance(name.value, str), \
                f"{path.name}:{call.lineno} names its behaviour with an expression, not a literal"
            assert name.value in CATALOGUE, \
                f"{path.name}:{call.lineno} speaks as unknown {name.value!r}"
            used.add(name.value)
    assert used == set(CATALOGUE), f"catalogued but never said: {set(CATALOGUE) - used}"


# ── in a real run ────────────────────────────────────────────────────────────────────────────────

class _Seeing:
    def __init__(self, turns):
        self.turns, self.calls, self.seen = list(turns), 0, []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.seen.append([dict(m) for m in messages])
        turn = self.turns[min(self.calls, len(self.turns) - 1)]
        self.calls += 1
        return turn


async def test_a_nudge_reaches_the_model_tagged_and_the_run_says_which_spoke(tmp_path):
    reg = ToolRegistry([FilesTool()])
    args = json.dumps({"action": "list", "path": str(tmp_path)})
    llm = _Seeing([AssistantTurn(content="", tool_calls=[ToolCall(f"c{i}", "files", args)])
                   for i in range(4)] + [AssistantTurn(content="done", tool_calls=[])])
    out = []
    await run_agent("review", llm, reg, out.append, max_steps=20, verify_before_done=False)
    told = [m["content"] for m in llm.seen[-1] if m["role"] == "user"
            and isinstance(m["content"], str) and m["content"].startswith("[Glyph · read_loop]\n")]
    assert len(told) == 1 and "the same call several times in a row" in told[0]
    spoke_ = [e for e in out if e.type == "behaviour_spoke" and e.name == "read_loop"]
    assert len(spoke_) == 1 and spoke_[0].tokens == len(told[0]) // 4


async def test_a_guard_inside_a_tool_result_says_its_name_without_a_message(tmp_path):
    """repeat_skip answers in the tool result, not in a user turn — it still shows it spoke."""
    reg = ToolRegistry([FilesTool()])
    args = json.dumps({"action": "write", "path": str(tmp_path / "a.py"), "content": "x"})
    other = json.dumps({"action": "list", "path": str(tmp_path)})
    turns = [AssistantTurn(content="", tool_calls=[ToolCall(f"c{i}", "files", a)])
             for i, a in enumerate([args, other, args, other, args])]
    turns.append(AssistantTurn(content="done", tool_calls=[]))
    out = []
    llm = _Seeing(turns)
    await run_agent("x", llm, reg, out.append, max_steps=20, verify_before_done=False)
    skips = [e for e in out if e.type == "behaviour_spoke" and e.name == "repeat_skip"]
    assert skips and all(e.tokens == len(REPEAT_SKIP) // 4 for e in skips)
    seen = llm.seen[-1]                              # everything the model was shown, at the end
    # no user turn speaks as repeat_skip — its words are not a message of their own …
    assert not [m for m in seen if m["role"] == "user"
                and "[Glyph · repeat_skip]" in str(m.get("content"))]
    # … they sit in the skipped call's tool result, as the tool's error, untagged
    in_results = [json.loads(m["content"]) for m in seen if m["role"] == "tool"
                  and REPEAT_SKIP in json.loads(m["content"]).get("error", "")]
    assert len(in_results) == len(skips)
    assert all(r == {"ok": False, "repeated": True, "error": REPEAT_SKIP} for r in in_results)


# ── on the record, never in the prompt ───────────────────────────────────────────────────────────

async def test_a_spoken_behaviour_is_kept_for_the_record_and_never_rebuilt_into_the_prompt():
    from glyph.agent.engine import Engine
    from glyph.persistence.db import Database

    db = await Database.connect(":memory:")
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "T")
    e = Engine.__new__(Engine)
    e.db = db
    await db.add_message("u1", "s1", "user", "do it", seq=await db.next_seq("s1"))
    await e._persist("s1", [ev.BehaviourSpoke(name="read_loop", tokens=42),
                            ev.BehaviourSpoke(name="cut_off", tokens=9, delegation_id="d1"),
                            ev.AssistantMessageComplete(content="done")])
    rows = await db.get_messages("s1")
    kept = [r for r in rows if r["role"] == "behaviour"]
    assert [json.loads(r["content"]) for r in kept] == [{"name": "read_loop", "tokens": 42},
                                                        {"name": "cut_off", "tokens": 9}]
    assert kept[1]["delegation_id"] == "d1"
    history = await e._build_history("s1", None, limit=100_000)
    assert all(m["role"] in ("user", "assistant", "system") for m in history)
    assert not any("read_loop" in (m.get("content") or "") for m in history)
    # a sub-agent's thread shows its steps and what it said — not the loop's bookkeeping
    assert not [r for r in await db.get_delegation_thread("d1") if r.get("role") == "behaviour"]
