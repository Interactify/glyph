"""What a plain chat pays before the person's first word — measured on the REAL composition.

Measured 2026-09-24, before phase 1: ≈13,200 tokens — 46 tool schemas ≈10,670 plus a persona of
≈2,550 — in every prompt of a plain run. Tools on demand and the persona on a budget took that to a
core of six schemas and a persona of ≈600.

Nothing here is a copy of the engine's composition. The run is a real `Engine._run` over the real
`server.build_registry`, and what is measured is what the model was SENT on its first call: the
system message and the tool schemas. A contributor added to every plain run, a tool added to the
core, or a persona that grows shows up here as a number, with the bill that explains it.
"""
from __future__ import annotations

import json

import pytest

from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn
from glyph.knowledge.store import KnowledgeStore

#: The plain-chat budget: system prompt + exposed schemas, in the bill's own chars/4 estimate.
BUDGET = 2_500
#: Headroom kept under it. A change that eats the margin tightens a description; it does not raise
#: the budget (phase-1 final review, when `remember` joined the core).
MARGIN = 60
#: With every plugin off, Glyph is a chat with four tools (docs/harness.md law 8, the tool protocol:
#: read, edit, run and find a tool) — files, shell, find_tool, clarify. Measured 2026-09-25 by the
#: probe `expose_core(build_registry(None, None), those four)`: the four schemas 1,150 (find_tool
#: 248, because delegate/plan_project/remember are hidden and named in its description), and a
#: projected plain chat of ≈1,826 against the seven-tool core's 2,438. The same margin applies.
KERNEL_BUDGET = 1_900
KERNEL_SCHEMAS = 1_200


class _Recording:
    def __init__(self):
        self.calls: list[tuple[list[dict], list[dict]]] = []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.calls.append(([dict(m) for m in messages], list(tools or [])))
        return AssistantTurn(content="done", tool_calls=[])


async def _first_call(db, tmp_path, monkeypatch, *, plan_mode=False, work=None, repos=0):
    """Run one real top-level turn; return (system text, schemas, bill) of its first model call.
    `repos`: how many repositories (parts) the project has — each on-request plugin a repository
    activates adds its tool's name to find_tool's listing (release gap, the business picture)."""
    from glyph import server
    monkeypatch.setattr(server, "mcp_manager", None)       # no connected MCP servers
    await db.create_project("p1", "P")
    for i in range(repos):
        (tmp_path / f"repo{i}").mkdir()
        await db.create_part("p1", f"repo{i}", str(tmp_path / f"repo{i}"))
    await db.create_session("s1", "p1", "S")
    if work is not None:
        await db.set_session_working_dir("s1", str(work))
    if plan_mode:
        await db.set_plan_mode("s1", True)
    llm = _Recording()
    seen: list[dict] = []
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))   # built-in skills only
    eng = Engine(db=db, llm_factory=lambda model=None: llm, registry_factory=server.build_registry,
                 store_factory=lambda pid: store, broadcast=seen.append,
                 reflect_enabled=lambda: False, verify_enabled=lambda: False)
    eng.start()
    await eng.enqueue("s1", "p1", "hello")
    await eng.resume()
    await eng.queue_idle()
    assert llm.calls, "the run made no model call"
    messages, schemas = llm.calls[0]
    system = "\n\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "system")
    bill = next(d for d in seen if d.get("type") == "context_usage")["bill"]
    return system, schemas, bill


def _format_bill(bill: list[dict]) -> str:
    rows = sorted(bill, key=lambda r: -r["tokens"])
    return "\n".join(f"  {r['tokens']:>6}  {r['name']}" for r in rows)


@pytest.mark.parametrize("repos", [0, 1, 2])
async def test_a_plain_chat_costs_at_most_2500_tokens_before_the_first_word(db, tmp_path, monkeypatch,
                                                                            repos):
    """With 0, 1 and 2 repositories (phase 5 final review M8: the budget held only with none)."""
    system, schemas, bill = await _first_call(db, tmp_path, monkeypatch, repos=repos)
    system_toks = len(system) // 4
    schema_toks = sum(len(json.dumps(s)) // 4 for s in schemas)
    total = system_toks + schema_toks
    print(f"\nplain chat ({repos} repos): system {system_toks} + {len(schemas)} schemas {schema_toks} = {total}\n"
          + _format_bill(bill))
    assert total <= BUDGET - MARGIN, (
        f"a plain chat costs {total} tokens before the first word (budget {BUDGET}, margin {MARGIN}): "
        f"system {system_toks} + {len(schemas)} schemas {schema_toks}\n{_format_bill(bill)}")


async def test_the_bill_names_what_the_model_was_sent(db, tmp_path, monkeypatch):
    """The bill is the same prompt, itemised: every exposed schema has its row, the persona leads."""
    _system, schemas, bill = await _first_call(db, tmp_path, monkeypatch)
    names = [r["name"] for r in bill]
    assert names[0] == "persona" and names[-1] == "history"
    assert sorted(n for n in names if n.startswith("tools:")) == sorted(
        f"tools:{s['function']['name']}" for s in schemas)


async def test_a_session_without_a_working_dir_bills_no_workdir(db, tmp_path, monkeypatch):
    _s, _t, bill = await _first_call(db, tmp_path, monkeypatch)
    names = [r["name"] for r in bill]
    assert "no_workdir" in names and "workdir" not in names and "plan_mode" not in names


async def test_a_session_with_a_working_dir_bills_workdir_instead(db, tmp_path, monkeypatch):
    work = tmp_path / "w"
    work.mkdir()
    _s, _t, bill = await _first_call(db, tmp_path, monkeypatch, work=work)
    names = [r["name"] for r in bill]
    assert "workdir" in names and "no_workdir" not in names


async def test_plan_mode_bills_its_instruction(db, tmp_path, monkeypatch):
    _s, _t, bill = await _first_call(db, tmp_path, monkeypatch, plan_mode=True)
    assert "plan_mode" in [r["name"] for r in bill]
