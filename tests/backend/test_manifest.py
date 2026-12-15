"""Every prompt is a named, costed manifest.

The prompt a local model sees was a string grown by appends — the persona, then whatever each
caller glued on — and "what is this turn made of, and what does each part cost" could only be
answered by reading code. A manifest names every contributor, and its bill says what each one, each
exposed tool schema and the conversation so far cost, so the answer is a row in the record.
"""
import json

from pydantic import BaseModel

from glyph.agent import events as ev
from glyph.agent.llm import AssistantTurn
from glyph.agent.loop import _estimate_tokens, run_agent
from glyph.agent.manifest import Contributor, Manifest
from glyph.agent.persona import SYSTEM_PERSONA
from glyph.tools.base import Tool, ToolRegistry


# ---- the manifest ------------------------------------------------------------------------------

def test_empty_or_whitespace_text_is_not_a_contributor():
    m = Manifest()
    m.add("persona", "You are Glyph.")
    m.add("charter", "")
    m.add("project_map", "   \n\t ")
    assert m.names() == ["persona"]


def test_render_keeps_insertion_order():
    m = Manifest()
    m.add("persona", "P")
    m.add("charter", "C")
    m.add("project_map", "M")
    assert m.render() == "P\n\nC\n\nM"


def test_the_same_name_twice_joins_its_texts_in_place():
    m = Manifest()
    m.add("persona", "P")
    m.add("extra", "one")
    m.add("charter", "C")
    m.add("extra", "two")
    assert m.names() == ["persona", "extra", "charter"]
    assert m.render() == "P\n\none\n\ntwo\n\nC"


def test_a_contributor_is_a_name_and_its_text():
    c = Contributor(name="persona", text="P")
    assert (c.name, c.text) == ("persona", "P")


def test_the_bill_names_contributors_then_each_tool_then_history():
    m = Manifest()
    m.add("persona", "x" * 400)
    m.add("charter", "y" * 80)
    tools = [{"type": "function", "function": {"name": "shell", "description": "run", "parameters": {}}},
             {"type": "function", "function": {"name": "files", "description": "rw", "parameters": {}}}]
    history = [{"role": "user", "content": "z" * 40}]
    bill = m.bill(tools=tools, history=history)
    assert [r["name"] for r in bill] == ["persona", "charter", "tools:shell", "tools:files", "history"]
    assert bill[0]["tokens"] == 100 and bill[1]["tokens"] == 20
    # the same char/4 rate the context meter uses, so the bill and the bar agree
    assert bill[2]["tokens"] == len(json.dumps(tools[0])) // 4
    assert bill[-1]["tokens"] == _estimate_tokens(history) == 10


def test_an_empty_history_still_has_its_row():
    m = Manifest()
    m.add("persona", "P")
    assert m.bill(tools=[], history=[])[-1] == {"name": "history", "tokens": 0}


# ---- every run has a bill ----------------------------------------------------------------------

class _Args(BaseModel):
    text: str = ""


class _Named(Tool):
    args_model = _Args

    def __init__(self, name):
        self.name, self.description = name, f"the {name} tool"

    async def run(self, args):
        return {"ok": True}


class _Answers:
    """Answers at once, and keeps the system prompt it was handed."""
    def __init__(self):
        self.system = None

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.system = messages[0]["content"]
        return AssistantTurn(content="done", tool_calls=[], usage={
            "prompt": 900, "prompt_last": 900, "completion": 10, "wait_ms": 1, "gen_ms": 5})


async def _run(**kw):
    events, llm = [], _Answers()
    reg = ToolRegistry([_Named("shell"), _Named("files")])
    await run_agent("t", llm, reg, events.append, max_steps=1, context_limit=150_000,
                    model="m", verify_before_done=False, **kw)
    usages = [e for e in events if isinstance(e, ev.ContextUsage)]
    return llm, usages


async def test_every_context_usage_carries_the_bill_naming_persona_and_every_tool():
    _, usages = await _run(extra_system="PROJECT ROLE")
    assert len(usages) >= 2, "the pre-call estimate and the server's measurement"
    for u in usages:
        names = [r["name"] for r in u.bill]
        assert names[0] == "persona"
        assert "extra" in names
        assert "tools:shell" in names and "tools:files" in names
        assert names[-1] == "history"


async def test_extra_system_alone_is_the_same_prompt_as_before():
    llm, _ = await _run(extra_system="PROJECT ROLE")
    assert llm.system == f"{SYSTEM_PERSONA}\n\nPROJECT ROLE"


async def test_a_given_manifest_is_the_system_prompt_with_persona_added_first():
    m = Manifest()
    m.add("charter", "CHARTER")
    llm, usages = await _run(manifest=m)
    assert llm.system == f"{SYSTEM_PERSONA}\n\nCHARTER"
    assert [r["name"] for r in usages[0].bill][:2] == ["persona", "charter"]
    assert m.names() == ["charter"], "the caller's manifest is not mutated by the loop"


async def test_a_manifest_that_names_its_own_persona_keeps_it():
    m = Manifest()
    m.add("persona", "SHORT PERSONA")
    m.add("charter", "CHARTER")
    llm, _ = await _run(manifest=m)
    assert llm.system == "SHORT PERSONA\n\nCHARTER"


async def test_no_think_is_a_contributor_of_its_own():
    class _NoEffort(_Answers):
        supports_effort = False

    events, llm = [], _NoEffort()
    await run_agent("t", llm, ToolRegistry([]), events.append, max_steps=1, context_limit=150_000,
                    model="m", verify_before_done=False, think=False)
    usage = next(e for e in events if isinstance(e, ev.ContextUsage))
    assert [r["name"] for r in usage.bill] == ["persona", "no_think", "history"]
    assert llm.system == f"{SYSTEM_PERSONA}\n\n/no_think"


# ---- the bill is recorded ----------------------------------------------------------------------

async def test_the_run_hands_the_bill_to_record_turn():
    seen = []

    async def record(**kw):
        seen.append(kw)

    await _run(extra_system="ROLE", record_turn=record)
    assert len(seen) == 1
    assert [r["name"] for r in seen[0]["bill"]][:2] == ["persona", "extra"]


async def test_a_row_written_through_record_turn_carries_the_bill(db):
    from glyph.agent.engine import Engine
    eng = Engine.__new__(Engine)
    eng.db = db
    record = eng._turn_recorder("s1", "d1")
    bill = [{"name": "persona", "tokens": 640}, {"name": "tools:shell", "tokens": 90},
            {"name": "history", "tokens": 12}]
    await record(model="m", context_limit=150_000, estimate=800, calib=1.0, prompt_tokens=900,
                 completion_tokens=10, wait_ms=1, gen_ms=5, bill=bill)
    rows = await db.get_turn_metrics("s1")
    assert rows[0]["bill"] == bill                     # decoded: a list, not the stored JSON text


async def test_a_row_without_a_bill_stores_null(db):
    await db.add_turn_metric(session_id="s1", delegation_id=None, model="m", context_limit=1,
                             estimate=1, calib=1.0, prompt_tokens=1, completion_tokens=1,
                             wait_ms=0, gen_ms=0)
    assert (await db.get_turn_metrics("s1"))[0]["bill"] is None


async def test_a_database_from_before_the_bill_gains_the_column(tmp_path):
    """An existing install's turn_metric has no `bill` column; CREATE TABLE IF NOT EXISTS will not
    add one, so the migration must, or every record_turn on that install fails (silently — the loop
    swallows recording errors) and the record stays empty."""
    import aiosqlite
    from glyph.persistence.db import Database
    path = str(tmp_path / "old.db")
    async with aiosqlite.connect(path) as conn:
        await conn.execute(
            "CREATE TABLE turn_metric (id TEXT PRIMARY KEY, session_id TEXT NOT NULL, "
            "delegation_id TEXT, model TEXT, context_limit INTEGER, estimate INTEGER, calib REAL, "
            "prompt_tokens INTEGER, completion_tokens INTEGER, wait_ms INTEGER, gen_ms INTEGER, "
            "created_at TEXT DEFAULT (datetime('now')))")
        await conn.commit()
    db = await Database.connect(path)
    try:
        await db.add_turn_metric(session_id="s1", delegation_id=None, model="m", context_limit=1,
                                 estimate=1, calib=1.0, prompt_tokens=1, completion_tokens=1,
                                 wait_ms=0, gen_ms=0, bill=[{"name": "history", "tokens": 3}])
        assert (await db.get_turn_metrics("s1"))[0]["bill"] == [{"name": "history", "tokens": 3}]
    finally:
        await db.close()


async def test_a_damaged_bill_reads_as_none_not_as_a_string(db):
    """A reader gets a list or None — never the stored text it would have to know to parse."""
    await db.add_turn_metric(session_id="s1", delegation_id=None, model="m", context_limit=1,
                             estimate=1, calib=1.0, prompt_tokens=1, completion_tokens=1,
                             wait_ms=0, gen_ms=0, bill=[{"name": "history", "tokens": 3}])
    await db.conn.execute("UPDATE turn_metric SET bill = 'not json' WHERE session_id = 's1'")
    await db.conn.commit()
    assert (await db.get_turn_metrics("s1"))[0]["bill"] is None
