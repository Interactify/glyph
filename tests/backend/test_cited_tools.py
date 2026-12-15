"""One mechanism: the tools a run's own text cites are the tools it is shown.

The phase-1 review found several run types handed text naming tools they were not shown — a plan
leaf told to ask with a tool it could not see, a planning phase citing an interview tool that was
one `find_tool` away, a directive saying "use the browser" to a run whose list had no browser. The
spec's law ("nothing unreachable", docs/harness.md) is that a run's text and its tool list agree.

`cited_tools` reads a tool as cited when its name is in backticks (`browser`, `skills action=load`)
or written as a call (`checklist(`). A plain word never counts: "search the web" in prose must
not put `search` in every prompt. `run_agent` applies it to everything the run is told except the
persona — the manifest and the task text — before the first turn, so every run type gets it from
the one place they all pass through.

The regression half drives each run type the engine composes without a live model through the real
`Engine._run` and the real `server.build_registry`, and checks every model call: each registry
tool the prompt cites is in the list the model was offered.
"""
from __future__ import annotations

import json
import re

import pytest
import pytest_asyncio

from glyph.agent.engine import Engine, SUB_AGENT_CORE, expose_core
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import run_agent
from glyph.agent.manifest import Manifest, cited_tools
from glyph.builtin.tools import FilesTool, SkillsTool
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import Tool, ToolRegistry
from pydantic import BaseModel


class _Args(BaseModel):
    text: str = ""


class _Stub(Tool):
    args_model = _Args

    def __init__(self, name: str, description: str = ""):
        self.name = name
        self.description = description or name

    async def run(self, args):
        return {"ok": True}


def _reg(*names):
    return ToolRegistry([FilesTool(), *(_Stub(n) for n in names)])


# ---- the function --------------------------------------------------------------------------------

def test_a_name_in_backticks_is_cited():
    assert cited_tools("Look at it with `browser` first.", _reg("browser", "search")) == ["browser"]


def test_a_name_leading_a_backticked_call_is_cited():
    reg = _reg("skills", "task_write")
    assert cited_tools("use `skills action=load`, then `task_write(title, ...)`", reg) == [
        "skills", "task_write"]


def test_a_name_written_as_a_call_is_cited():
    assert cited_tools("call checklist(items=...) to track it", _reg("checklist")) == ["checklist"]


def test_a_plain_word_is_not_cited():
    reg = _reg("search", "browser", "python", "files")
    assert cited_tools("Search the web, open a browser, read the files, run python.", reg) == []


def test_only_registry_names_are_cited_and_a_longer_word_is_not_a_call():
    reg = _reg("search")
    assert cited_tools("run `git stash` and `npm test`; research(x) is prose", reg) == []
    assert cited_tools("`searching` is not `search`", reg) == ["search"]


def test_each_name_once_in_order_of_first_citation():
    reg = _reg("browser", "search")
    assert cited_tools("`search`, then `browser`, then `search` again", reg) == ["search", "browser"]


def test_an_mcp_adapter_name_is_cited_like_any_other():
    reg = _reg("fennara__add-node")
    assert cited_tools("add it with `fennara__add-node`", reg) == ["fennara__add-node"]


# ---- run_agent applies it before the first turn --------------------------------------------------

class _Recording:
    def __init__(self, turns=()):
        self.turns = list(turns)
        self.tools_seen: list[set[str]] = []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.tools_seen.append({t["function"]["name"] for t in (tools or [])})
        return self.turns.pop(0) if self.turns else AssistantTurn(content="done", tool_calls=[])


async def test_the_manifest_and_the_task_expose_what_they_cite():
    reg = expose_core(_reg("browser", "github", "python"), {"files", "find_tool"})
    m = Manifest()
    m.add("role", "When you need to look, use `browser`.")
    llm = _Recording()
    await run_agent("then file it with github(...)", llm, reg, lambda e: None, manifest=m,
                    verify_before_done=False)
    assert {"browser", "github"} <= llm.tools_seen[0]
    assert "python" not in llm.tools_seen[0]              # named nowhere, still one find_tool away


async def test_the_persona_is_not_read_for_citations():
    reg = expose_core(_reg("github"), {"files", "find_tool"})
    m = Manifest()
    m.add("persona", "You may use `github`.")
    llm = _Recording()
    await run_agent("hello", llm, reg, lambda e: None, manifest=m, verify_before_done=False)
    assert "github" not in llm.tools_seen[0]


async def test_a_loaded_skill_exposes_the_tools_its_body_cites(tmp_path):
    from glyph.knowledge.models import Skill
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    store.save_skill(Skill(name="Deploy", description="d", body="Check it live with `browser`.",
                           tier="project"))
    sk = SkillsTool()
    reg = expose_core(ToolRegistry([FilesTool(), sk, _Stub("browser")]), {"files", "skills", "find_tool"})
    sk.store, sk.registry = store, reg
    out = await sk.run(sk.args_model(action="load", name="Deploy"))
    assert out["ok"] is True
    assert "browser" in {s["function"]["name"] for s in reg.schemas()}


# ---- the regression: every run type, the real engine, the real registry --------------------------

@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


def _call(cid, name, args):
    return AssistantTurn(content="", tool_calls=[ToolCall(id=cid, name=name, arguments=json.dumps(args))])


def _cites(text: str, names) -> set[str]:
    """Independent of `cited_tools` on purpose: a name in backticks (alone or leading the span) or
    written as a call. If the two ever disagree, this test is the one that says what the text says."""
    out = set()
    for n in names:
        e = re.escape(n)
        if re.search(rf"`\s*{e}(?:`|[\s(])", text) or re.search(rf"(?<![\w.-]){e}\(", text):
            out.add(n)
    return out


class _Driver:
    """A model that records every call with the registries alive at that moment, and answers from a
    script (then "done")."""

    def __init__(self, regs, turns=()):
        self.regs = regs
        self.turns = list(turns)
        self.calls: list[tuple[str, set[str], list[tuple[set[str], set[str]]]]] = []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        offered = {t["function"]["name"] for t in (tools or [])}
        text = "\n\n".join(str(m.get("content") or "") for m in messages
                           if m.get("role") in ("system", "user"))
        snaps = [(set(r.names()), set(r.names()) - {t.name for t in r.hidden()}) for r in self.regs
                 if hasattr(r, "hidden")]
        self.calls.append((text, offered, snaps))
        return self.turns.pop(0) if self.turns else AssistantTurn(content="done", tool_calls=[])


def _violations(driver) -> list[str]:
    out = []
    checked = 0
    for i, (text, offered, snaps) in enumerate(driver.calls):
        if not offered:
            continue           # a utility side-call (extraction, ending, compaction): no tool list
        regs = [names for names, shown in snaps if shown == offered]
        assert regs, f"call {i}: no registry alive shows exactly {sorted(offered)}"
        checked += 1
        missing = _cites(text, regs[0]) - offered
        if missing:
            out.append(f"call {i}: cites {sorted(missing)} but was offered {sorted(offered)}")
    assert checked, "no model call with a tool list was made"
    return out


async def _drive(db, tmp_path, monkeypatch, *, text="hello", kind="normal", work=False,
                 plan_mode=False, force_skill=None, run_mode="normal", turns=(), store=None,
                 setup=None, engine_setup=None):
    from glyph import server
    monkeypatch.setattr(server, "mcp_manager", None)
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S", kind=kind)
    wd = tmp_path / "w"
    if work:
        wd.mkdir(exist_ok=True)
        await db.set_session_working_dir("s1", str(wd))
    if plan_mode:
        await db.set_plan_mode("s1", True)
    store = store or KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    if setup is not None:
        await setup(db, store, wd)
    regs: list = []

    def factory(store=None, disabled=None, *, project_id=None):
        reg = server.build_registry(store, disabled, project_id=project_id)
        regs.append(reg)
        return reg

    driver = _Driver(regs, turns)
    eng = Engine(db=db, llm_factory=lambda model=None: driver, registry_factory=factory,
                 store_factory=lambda pid: store, broadcast=lambda e: None,
                 reflect_enabled=lambda: False, verify_enabled=lambda: False)
    if engine_setup is not None:
        engine_setup(eng)
    eng.start()
    await eng.enqueue("s1", "p1", text, force_skill=force_skill, run_mode=run_mode, verify=False)
    await eng.resume()
    await eng.queue_idle()
    return driver


async def test_plain_chat(db, tmp_path, monkeypatch):
    d = await _drive(db, tmp_path, monkeypatch)
    assert _violations(d) == []


async def test_chat_with_a_working_dir(db, tmp_path, monkeypatch):
    d = await _drive(db, tmp_path, monkeypatch, work=True)
    assert _violations(d) == []


async def test_plan_mode(db, tmp_path, monkeypatch):
    d = await _drive(db, tmp_path, monkeypatch, plan_mode=True)
    assert "`plan`" in d.calls[0][0]
    assert _violations(d) == []


@pytest.mark.parametrize("phase,ledger,large", [
    ("scope", True, False), ("scope", False, False), ("components", False, False),
    ("components", False, True), ("tree", False, False), ("tree", True, False)])
async def test_each_project_build_phase_and_its_nudges(db, tmp_path, monkeypatch, phase, ledger, large):
    """The phase is derived from disk; here it is set, and everything after is the engine's own —
    the phase instruction, its context, and the nudge re-runs that follow an unfinished phase."""
    async def _phase(item, store, *, advance=False):
        return phase, "", ledger

    def _setup(eng):
        eng._project_build_phase = _phase
        async def _window(ref, settings):          # the main model's listed window decides its tier
            return 1_048_576 if large else 38_400
        eng._listed_window = _window

    d = await _drive(db, tmp_path, monkeypatch, work=True, force_skill="project-build",
                     engine_setup=_setup)
    assert _violations(d) == []


@pytest.mark.parametrize("playbook", [None, "implement", "research", "review", "design"])
async def test_a_delegated_sub_agent_per_playbook(db, tmp_path, monkeypatch, playbook):
    args = {"task": "look into the failing build"} | ({"playbook": playbook} if playbook else {})
    d = await _drive(db, tmp_path, monkeypatch, work=True, turns=[_call("c1", "delegate", args)])
    assert len([c for c in d.calls if c[1]]) >= 3          # main, the sub-agent, main again
    assert _violations(d) == []


async def test_a_plan_leaf(db, tmp_path, monkeypatch):
    from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base

    async def _setup(db, store, wd):
        BlueprintStore(resolve_blueprint_base(str(wd), str(store.project_dir), "s1")).write_node(
            "s1", TaskNode(id="01", title="Write the readme",
                           body="Write README.md; look things up with `code_search` if unsure."))

    d = await _drive(db, tmp_path, monkeypatch, work=True, run_mode="execute_plan", setup=_setup)
    assert any("Write the readme" in c[0] for c in d.calls if c[1]), "the leaf never ran"
    assert _violations(d) == []


async def test_the_verifier(monkeypatch):
    from glyph import server
    monkeypatch.setattr(server, "mcp_manager", None)
    regs: list = []

    def factory(store, disabled):
        reg = server.build_registry(store, disabled)
        regs.append(reg)
        return reg

    driver = _Driver(regs, [AssistantTurn(content="GODKENDT\nall green", tool_calls=[])])
    eng = Engine.__new__(Engine)
    eng.broadcast = lambda data: None
    eng.registry_factory = factory
    eng.db = None
    eng.embedder = None
    eng.llm_factory = lambda model: driver
    eng._stop_sessions = set()
    eng._llm_settings = {}
    verifier = eng._make_verifier(project_id="p1", session_id="s1", store=None, main_model="m0",
                                  disabled_tools=set(), limit=8192, sub_cap=6, emit=lambda e: None)
    await verifier([{"role": "user", "content": "build it"}], task="Add a login page",
                   acceptance="the page renders")
    assert _violations(driver) == []


@pytest.mark.parametrize("kind", ["explore", "review", "findings", "github"])
async def test_a_reading_or_dispatched_run(db, tmp_path, monkeypatch, kind):
    d = await _drive(db, tmp_path, monkeypatch, work=True, kind=kind)
    assert _violations(d) == []


async def test_a_diagnose_run(db, tmp_path, monkeypatch):
    from glyph.improve.diagnose import DIAGNOSE_KIND
    d = await _drive(db, tmp_path, monkeypatch, work=True, kind=DIAGNOSE_KIND)
    assert _violations(d) == []


async def test_a_user_test_directive(db, tmp_path, monkeypatch):
    from glyph.improve.usertest import usertest_instructions
    text = "Act as a real user of this product at http://localhost:3000 and test it. " + usertest_instructions()
    assert "`browser`" in text
    d = await _drive(db, tmp_path, monkeypatch, work=True, kind="usertest", text=text)
    assert "browser" in d.calls[0][1]
    assert _violations(d) == []


async def test_the_user_test_coverage_nudge_names_the_browser():
    from glyph.improve.usertest import COVERAGE_NUDGE
    assert "`browser`" in COVERAGE_NUDGE


async def test_a_charter_directive(db, tmp_path, monkeypatch):
    """The charter directive is composed in server.py; its tool names are backticked there."""
    import inspect
    from glyph import server
    src = inspect.getsource(server.define_project_charter)
    assert "`browser`" in src and "`search`" in src
    text = ("2) LOOK at the running product at http://x with `browser` (navigate + screenshot).\n"
            "3) RESEARCH the web with `search`.")
    d = await _drive(db, tmp_path, monkeypatch, work=True, kind="charter", text=text)
    assert {"browser", "search"} <= d.calls[0][1]
    assert _violations(d) == []


async def test_a_forced_skill(db, tmp_path, monkeypatch):
    from glyph.knowledge.models import Skill
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    store.save_skill(Skill(name="Ship", description="d", body="Open the app with `preview`, then "
                                                               "file it with `github`.", tier="project"))
    d = await _drive(db, tmp_path, monkeypatch, work=True, force_skill="ship", store=store)
    assert {"preview", "github"} <= d.calls[0][1]
    assert _violations(d) == []


async def test_an_unreal_project_is_told_to_load_its_skill_with_skills(db, tmp_path, monkeypatch):
    from glyph.agent.engine_detect import engine_role_hint
    assert "`skills`" in engine_role_hint("unreal")
    d = await _drive(db, tmp_path, monkeypatch, text="add a jump to my unreal engine level")
    assert "skills" in d.calls[0][1]
    assert _violations(d) == []
