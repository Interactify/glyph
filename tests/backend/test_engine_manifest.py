"""The engine builds every prompt it sends as named contributors (agent/manifest.py).

Until this, the main run grew its system prompt by ~20 inline `role = (role + "\\n\\n" + X).strip()`
appends, so the only way to say what a turn was made of was to read the code that grew it. These
tests drive the real engine and read the bill the run itself emits: the names say which parts went
in, and the system message must carry exactly the words the old appends produced, in the same order
— whitespace at a join is the only thing allowed to differ (some appended texts began with "\\n\\n").
"""
import json
import re

import pytest_asyncio

from glyph.agent.context import _BRIEF_HEADER
from glyph.agent.engine import DELEGATION_RESULT_NOTE, Engine, build_workdir_note
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.persona import SYSTEM_PERSONA
from glyph.agent.playbooks import playbook_text
from glyph.agent.repo_digest import project_headline
from glyph.builtin.tools import DelegateTool
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry
from glyph.tools.shell import ShellTool

ROLE = "You are the booking assistant for Mina Barbershop."
CHARTER = "# Charter\nProduct: online booking for one barbershop."
BRIEF = "Mina Barbershop, Øverødvej 9A, Holte."
FACT = "prod-host is web1"


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


def _norm(text: str) -> str:
    """Any run of blank lines read as one. The old appends `.strip()`ped after each join and some
    texts (the workdir note) began with blank lines of their own, while the persona
    ends in a newline — so the joins legitimately differ in whitespace, and only there."""
    text = text.strip()
    if text.endswith("/no_think"):                  # the loop's own tail, not the engine's
        text = text[: -len("/no_think")].strip()
    return re.sub(r"\n\s*\n", "\n\n", text)


def _joined(parts: list[str]) -> str:
    """The old composition: the non-empty parts, in order, one blank line between them."""
    return _norm("\n\n".join(p for p in parts if p and p.strip()))


def _contributors(bill: list[dict]) -> list[str]:
    return [r["name"] for r in bill if not r["name"].startswith("tools:") and r["name"] != "history"]


class _Capture:
    """Answers every turn at once and records each system message it was given, in order."""

    def __init__(self, delegate: dict | None = None):
        self.systems: list[str] = []
        self.delegate = delegate
        self.calls = 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.calls += 1
        self.systems.append(next((m["content"] for m in messages if m["role"] == "system"), ""))
        if self.delegate is not None and self.calls == 1:
            return AssistantTurn(content="", tool_calls=[ToolCall("c1", "delegate", json.dumps(self.delegate))])
        return AssistantTurn(content="done", tool_calls=[])


async def _project(db, tmp_path):
    work = tmp_path / "shop"
    work.mkdir()
    (work / "package.json").write_text('{"name":"shop","dependencies":{"next":"14"}}')
    await db.create_project("p1", "P", role=ROLE)
    await db.set_steward("p1", charter=CHARTER)
    await db.create_session("s1", "p1", "S")
    await db.set_session_working_dir("s1", str(work))
    await db.set_session_brief("s1", BRIEF)
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    store.append_memory(FACT, "project")
    return str(work), store


async def _drive(db, tmp_path, llm, tools, store):
    seen: list[dict] = []
    eng = Engine(db=db, llm_factory=lambda model=None: llm,
                 registry_factory=lambda store=None, disabled=None: ToolRegistry(list(tools)),
                 store_factory=lambda pid: store, broadcast=seen.append,
                 reflect_enabled=lambda: False, verify_enabled=lambda: False)
    eng.start()
    await eng.enqueue("s1", "p1", "book a slot")
    await eng.resume()
    await eng.queue_idle()
    return seen


async def test_the_main_run_is_billed_by_name_and_says_exactly_what_it_said_before(db, tmp_path):
    work, store = await _project(db, tmp_path)
    llm = _Capture()
    seen = await _drive(db, tmp_path, llm, [], store)

    # What the pre-manifest appends produced for these inputs, built from the same constants.
    expected = _joined([
        SYSTEM_PERSONA,
        ROLE,
        "PROJECT CHARTER — the agreed mandate for this project. Align your work with it, and treat "
        "it as the authority on what this project is for:\n" + CHARTER,
        "Project map (use this as a starting point — no need to re-survey the structure):\n"
        + project_headline(work, parts=[]),
        build_workdir_note(work, parts=[]),
        "In large projects, use `code_search` to quickly find relevant code rather than listing "
        "whole directories.",
        store.render_context(),
        f"{_BRIEF_HEADER}\n\n{BRIEF}",
    ])
    assert _norm(llm.systems[0]) == expected

    usage = [d for d in seen if d.get("type") == "context_usage"]
    assert usage, "the run emitted no context_usage"
    names = _contributors(usage[0]["bill"])
    assert names[:3] == ["persona", "project_role", "charter"]
    # No `remote_ssh`: the ssh note travels in `shell`'s description (test_persona_budget.py).
    assert names == ["persona", "project_role", "charter", "project_map", "workdir",
                     "code_search_hint", "memory", "brief"], names


async def test_a_delegated_sub_agent_names_its_parts(db, tmp_path):
    work, store = await _project(db, tmp_path)
    llm = _Capture(delegate={"task": "build the booking page", "playbook": "implement"})
    seen = await _drive(db, tmp_path, llm, [ShellTool(), DelegateTool()], store)

    expected = _joined([SYSTEM_PERSONA, ROLE, store.render_context(), f"{_BRIEF_HEADER}\n\n{BRIEF}",
                        build_workdir_note(work, parts=[]),
                        playbook_text("implement"), DELEGATION_RESULT_NOTE])
    # The delegate returns at once (background, 9/10), so the main run's next turn can be asked
    # before the sub-agent's first: the sub-agent's is the system prompt that is not the main one.
    subs = [x for x in llm.systems[1:] if x != llm.systems[0]]
    assert subs, "the sub-agent was never asked"
    assert _norm(subs[0]) == expected

    # A ContextUsage carries no delegation id, and order no longer tells them apart; the sub-agent's
    # bill is the one with a sub_role. It must name exactly these parts.
    usage = [d for d in seen if d.get("type") == "context_usage"]
    sub_bills = [_contributors(u["bill"]) for u in usage if "sub_role" in _contributors(u["bill"])]
    assert sub_bills, "the sub-agent emitted no context_usage"
    assert sub_bills[0] == [
        "persona", "sub_role", "memory", "brief", "workdir", "playbook",
        "delegation_result"]


class _Verdict:
    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        return AssistantTurn(content="GODKENDT\nall green", tool_calls=[])


async def test_the_verifier_names_its_parts():
    eng = Engine.__new__(Engine)
    eng.broadcast = lambda data: None
    eng.registry_factory = lambda store, disabled: ToolRegistry([ShellTool()])
    eng.llm_factory = lambda model: _Verdict()
    eng._stop_sessions = set()
    eng._llm_settings = {}
    events: list = []
    verifier = eng._make_verifier(project_id="p1", session_id="s1", store=None, main_model="m0",
                                  disabled_tools=set(), limit=8192, sub_cap=6, emit=events.append)
    ok, _ = await verifier([{"role": "user", "content": "build it"}])
    assert ok is True
    usage = [e for e in events if getattr(e, "type", None) == "context_usage"]
    assert usage and _contributors(usage[0].bill) == ["persona", "verifier"]
