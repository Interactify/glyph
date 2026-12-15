"""Capabilities are declared plugins, and a run composes from the ones that are active.

docs/harness.md law 8: everything that is not the kernel is a plugin, and "off" means absent — no
schema, no prompt text. Before this, what a Godot project or a working directory added
to a run lived inline in `Engine._run` (`_run_evidence`, `_verifier_evidence` and five manifest
contributors). The declarations moved; the behaviour did not. So these tests hold two things:

- the contract: every plugin says what it is for and when not to have it, activation is evidence,
  and with nothing active a plain run is the kernel core and nothing else;
- no behaviour change: the REAL engine over the REAL `build_registry` shows the same tools and says
  the same words, in the same order, for each kind of evidence (the exposed sets below are the ones
  the pre-plugin engine produced; the Godot prompt is rebuilt from the same functions the old
  inline code called).
"""
from __future__ import annotations

import json
import re

import pytest
from pydantic import BaseModel

from glyph import plugins
from glyph.agent.engine import TOP_LEVEL_CORE, Engine
from glyph.agent.llm import AssistantTurn
from glyph.agent.persona import SYSTEM_PERSONA
from glyph.knowledge.store import KnowledgeStore
from glyph.plugins import Plugin, RunFacts
from glyph.tools.base import Tool
from tests.backend.test_prompt_budget import BUDGET, KERNEL_BUDGET, KERNEL_SCHEMAS, MARGIN

NAMES = (
    "godot", "engine_gateway", "code", "skills", "github", "images", "video", "browser",
    "release_gap", "business_picture", "product_check", "whole_system",
    "memory", "delegation", "computer",
)
CHARTER = "# Charter\nThe mandate."
CHARTER_TEXT = ("PROJECT CHARTER — the agreed mandate for this project. Align your work with it, "
                "and treat it as the authority on what this project is for:\n" + CHARTER)


def _always(cond) -> tuple[tuple[str, object], ...]:
    """A one-check `needs` tuple for a test's throwaway plugin — the why-not text is never read."""
    return (("(test)", cond),)


class _A(BaseModel):
    text: str = ""


class _Stub(Tool):
    """A tool with a name and, for a Fennara adapter, the MCP server it belongs to."""

    args_model = _A

    def __init__(self, name: str, server: str | None = None):
        self.name = name
        self.description = name
        self._server = server

    async def run(self, args):
        return {"ok": True}


def _registry(monkeypatch, disabled=None):
    """The real registry, plus what a connected install adds: this project's Fennara adapter,
    ANOTHER project's (which must never be exposed here), and the MCP gateway."""
    from glyph import server
    from glyph.plugins.godot.provision import server_name
    monkeypatch.setattr(server, "mcp_manager", None)
    reg = server.build_registry(None, disabled)
    reg.register(_Stub("fennara_scene", server_name("p1")))
    reg.register(_Stub("other_scene", "fennara:zzz"))
    for n in ("mcp_search", "mcp_call"):
        if n not in (disabled or set()):
            reg.register(_Stub(n))
    return reg


# ---- the contract --------------------------------------------------------------------------------

def test_the_plugins_are_the_declared_ones_in_order():
    assert tuple(p.name for p in plugins.PLUGINS) == NAMES


def test_every_plugin_says_what_it_is_for_and_when_not_to_have_it():
    for p in plugins.PLUGINS:
        assert p.purpose.strip(), p.name
        assert p.avoid_when.strip(), p.name
        assert p.slot is None or p.slot in plugins.SLOTS, p.name


def test_with_no_evidence_nothing_is_active_and_nothing_is_added(monkeypatch):
    reg = _registry(monkeypatch)
    facts = RunFacts()
    assert plugins.active(facts) == []
    assert plugins.evidence_tools(reg, facts) == []
    assert plugins.evidence_tools(reg, facts, verifier=True) == []
    assert plugins.contributors(facts) == []


@pytest.mark.parametrize("facts, active", [
    (RunFacts(engine="godot"), ["godot", "engine_gateway"]),
    (RunFacts(engine="unreal"), ["engine_gateway"]),
    (RunFacts(work_dir="/w"), ["code"]),
    (RunFacts(user_skills=True), ["skills"]),
    (RunFacts(github_credential=True), ["github"]),
    # image generation: installed (the tool is registered) AND turned on — either alone is not enough
    (RunFacts(image_gen_on=True), []),
    (RunFacts(registered=frozenset({"image"})), []),
    (RunFacts(image_gen_on=True, registered=frozenset({"image"})), ["images"]),
    # switched off for the PROJECT beats "installed" — the probe case (I1)
    (RunFacts(image_gen_on=True, registered=frozenset({"image"}), disabled_tools=frozenset({"image"})), []),
    # video: turned on AND registered (a server not known to lack a video model), as images
    (RunFacts(video_gen_on=True), []),
    (RunFacts(video_gen_on=True, registered=frozenset({"video"})), ["video"]),
    (RunFacts(video_gen_on=True, registered=frozenset({"video"}), disabled_tools=frozenset({"video"})), []),
    (RunFacts(registered=frozenset({"browser"})), ["browser"]),
    (RunFacts(registered=frozenset({"browser"}), disabled_tools=frozenset({"browser"})), []),
    # a project's own skill exists but is switched off is still NOT active — a distinct fact
    # from having none (the other probe case)
    (RunFacts(user_skill_disabled=True), []),
])
def test_activation_is_evidence(facts, active):
    assert [p.name for p in plugins.active(facts)] == active


@pytest.mark.parametrize("facts, tools", [
    (RunFacts(project_id="p1", engine="godot"), ["godot", "fennara_scene", "mcp_search", "mcp_call"]),
    (RunFacts(project_id="p1", engine="unreal"), ["mcp_search", "mcp_call"]),
    (RunFacts(work_dir="/w"), ["code_search"]),
    (RunFacts(user_skills=True), ["skills"]),
    # on request only: active, but nothing exposed before the first turn
    (RunFacts(github_credential=True, image_gen_on=True,
              registered=frozenset({"image", "browser"})), []),
])
def test_what_each_plugin_brings_to_a_run(monkeypatch, facts, tools):
    assert plugins.evidence_tools(_registry(monkeypatch), facts) == tools


# ---- why a plugin is inactive: one declaration answers both questions -----------------------------

def test_active_iff_why_inactive_is_empty():
    """`active_when` (all checks pass) and `why_inactive` (the first that fails) are read from the
    SAME `needs` — they cannot disagree about what the evidence says."""
    facts_matrix = [
        RunFacts(),
        RunFacts(engine="godot"), RunFacts(engine="unreal"), RunFacts(work_dir="/w"),
        RunFacts(user_skills=True), RunFacts(user_skill_disabled=True),
        RunFacts(github_credential=True),
        RunFacts(image_gen_on=True), RunFacts(registered=frozenset({"image"})),
        RunFacts(image_gen_on=True, registered=frozenset({"image"})),
        RunFacts(image_gen_on=True, registered=frozenset({"image"}), disabled_tools=frozenset({"image"})),
        RunFacts(registered=frozenset({"browser"})),
        RunFacts(registered=frozenset({"browser"}), disabled_tools=frozenset({"browser"})),
        RunFacts(parts=1), RunFacts(parts=2), RunFacts(parts=3),
    ]
    for p in plugins.declared():
        for f in facts_matrix:
            assert p.active_when(f) == (p.why_inactive(f) == ""), (p.name, f)


def test_the_two_probe_cases_give_the_specific_reason_not_the_generic_one():
    """Before this: images on-and-installed-but-switched-off-for-the-project read as "not
    installed", and a project's own skill switched off read as "no skill exists" — both wrong,
    because the reason was worded by hand from the combined condition instead of from `needs`."""
    images = next(p for p in plugins.declared() if p.name == "images")
    on_installed_but_off = RunFacts(image_gen_on=True, registered=frozenset({"image"}),
                                    disabled_tools=frozenset({"image"}))
    assert images.why_inactive(on_installed_but_off) == "the image tool is switched off for this project"
    no_server = RunFacts(image_gen_on=True, disabled_tools=frozenset())
    assert images.why_inactive(no_server) == "no model server offers an image model"

    skills = next(p for p in plugins.declared() if p.name == "skills")
    exists_but_off = RunFacts(user_skill_disabled=True)
    assert skills.why_inactive(exists_but_off) == "the project's own skill is switched off"
    none_at_all = RunFacts()
    assert (skills.why_inactive(none_at_all)
            == "no skill beyond Glyph's built-ins exists for this project")


def test_a_judge_of_godot_work_gets_the_godot_tools_and_nothing_else(monkeypatch):
    reg = _registry(monkeypatch)
    everything = RunFacts(project_id="p1", engine="godot", work_dir="/w", user_skills=True)
    assert plugins.evidence_tools(reg, everything, verifier=True) == ["godot", "fennara_scene"]
    assert plugins.evidence_tools(reg, RunFacts(project_id="p1", engine="unreal"), verifier=True) == []


def test_the_skills_hint_needs_the_skills_tool():
    assert plugins.contributors(RunFacts(user_skills=True)) == []
    [(name, _t)] = plugins.contributors(RunFacts(user_skills=True, registered=frozenset({"skills"})))
    assert name == "skills_hint"


def test_contributors_are_asked_for_by_slot():
    facts = RunFacts(engine="unreal", work_dir="/w", user_skills=True,
                     registered=frozenset({"skills", "delegate"}), spare_slots=2)
    assert [n for n, _ in plugins.contributors(facts, slot="after_role")] == ["engine_hint"]
    assert [n for n, _ in plugins.contributors(facts, slot="after_workdir")] == ["code_search_hint"]
    assert [n for n, _ in plugins.contributors(facts, slot="after_research_note")] == ["skills_hint"]
    assert [n for n, _ in plugins.contributors(facts, slot="after_run_directives")] == ["delegation_hint"]
    assert [n for n, _ in plugins.contributors(facts)] == ["engine_hint", "code_search_hint",
                                                          "skills_hint", "delegation_hint"]


def test_every_plugin_shows_its_price(monkeypatch):
    reg = _registry(monkeypatch)
    facts = RunFacts(project_id="p1", engine="godot")
    by = {p.name: p for p in plugins.PLUGINS}
    schemas = sum(len(json.dumps(reg.get(n).json_schema())) // 4
                  for n in ("godot", "fennara_scene"))
    words = sum(len(t) // 4 for _n, t in by["godot"].contributors(facts))
    assert plugins.price(by["godot"], reg, facts) == schemas + words
    code_facts = RunFacts(work_dir="/w")
    code = len(json.dumps(reg.get("code_search").json_schema())) // 4 + len(
        by["code"].contributors(code_facts)[0][1]) // 4
    assert plugins.price(by["code"], reg, code_facts) == code
    # an on-request plugin costs nothing per turn until its tool is fetched — and says what it owns
    assert plugins.price(by["github"], reg, facts) == 0
    assert by["github"].on_request == ("github",)


def test_the_price_of_a_hint_includes_a_tool_it_only_CITES(monkeypatch):
    """The Unreal case (I2): the non-Godot engine hint sends the model to `skills` with a backtick
    (`skills`) but never lists it in `tools()` — the loop exposes a tool a run's text cites
    regardless (agent.manifest.cited_tools), so a real run pays for that schema. Before this,
    `price` left it out and undercounted."""
    # "godot" gated out, as a real Unreal run's registry would have it (gate_for_engine) — the
    # hint's OWN `` `godot` `` mention must not ALSO price a tool that was never there to cite.
    reg = _registry(monkeypatch, {"godot"})
    facts = RunFacts(project_id="p1", engine="unreal")
    engine_gateway = next(p for p in plugins.PLUGINS if p.name == "engine_gateway")
    [(_n, hint)] = engine_gateway.contributors(facts)
    assert "`skills`" in hint
    own_schemas = sum(len(json.dumps(reg.get(n).json_schema())) // 4 for n in ("mcp_search", "mcp_call"))
    skills_schema = len(json.dumps(reg.get("skills").json_schema())) // 4
    words = len(hint) // 4
    assert plugins.price(engine_gateway, reg, facts) == own_schemas + skills_schema + words
    assert skills_schema > 0    # the leak this test pins: without it, price would undercount


# ---- the facts, gathered once --------------------------------------------------------------------

async def test_run_facts_are_gathered_from_the_run_itself(db, tmp_path, monkeypatch):
    from glyph.knowledge.models import Skill
    from glyph.plugins.godot import provision
    from glyph.plugins.facts import gather_run_facts
    monkeypatch.setattr(provision, "fennara_launcher", lambda: "/x/fennara-mcp")
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S", kind="review")
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    store.save_skill(Skill(name="Deploy", description="d", body="rsync", tier="project"))
    session = {"id": "s1", "kind": "review", "working_dir": "/w"}
    facts = await gather_run_facts(db, store, project_id="p1", session=session,
                                   settings={"godot_backend": "fennara"}, engine="godot",
                                   registry=_registry(monkeypatch))
    assert facts.project_id == "p1" and facts.engine == "godot" and facts.engine_backend == "fennara"
    assert facts.work_dir == "/w" and facts.session_kind == "review"
    assert facts.user_skills and facts.fennara_installed
    assert "skills" in facts.registered
    # a skill switched off for the project is not evidence, but exists-and-disabled is a DIFFERENT
    # fact from having none at all (the skills plugin's probe case); the backend defaults like the
    # engine's
    off = await gather_run_facts(db, store, project_id="p1", session={"id": "s1"}, settings={},
                                 engine="", disabled_skills={"Deploy"})
    assert not off.user_skills and off.user_skill_disabled and off.engine_backend == "both"
    # the token itself is never stored on the facts — only the derived boolean a plugin reads
    secret = await gather_run_facts(db, store, project_id="p1", session={"id": "s1"}, settings={
        "github_bot_token": "secret", "image_gen_enabled": True}, engine="")
    assert secret.github_credential and secret.image_gen_on
    assert "secret" not in repr(secret) and "github_bot_token" not in repr(secret)


# ---- the engine composes from them ---------------------------------------------------------------

class _Recording:
    """Records each model call's system text and tool names; plays `turns`, then says `done`."""

    def __init__(self, turns=(), last="done"):
        self.calls: list[tuple[str, set[str]]] = []
        self.asked: list[str] = []          # each call's user text
        self.turns = list(turns)
        self.last = last

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        system = "\n\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "system")
        self.calls.append((system, {t["function"]["name"] for t in (tools or [])}))
        self.asked.append("\n\n".join(str(m.get("content") or "") for m in messages
                                       if m.get("role") == "user"))
        return self.turns.pop(0) if self.turns else AssistantTurn(content=self.last, tool_calls=[])


async def _run(db, tmp_path, monkeypatch, *, files=None, kind="normal", text="hello", settings=None,
               fennara=False, skill=False, disabled=(), llm=None, verify=False,
               deep_research=False, run_mode="normal", tree=None):
    """One real top-level run; returns (system text, exposed tool names, contributor names) of its
    first model call. Pass `llm` to script the run and read every call it made."""
    from glyph import server
    from glyph.knowledge.models import Skill
    from glyph.plugins.godot import provision
    monkeypatch.setattr(server, "mcp_manager", None)
    monkeypatch.setattr(provision, "fennara_launcher", lambda: "/x/fennara-mcp" if fennara else None)
    monkeypatch.setattr(provision, "installed_fennara_version", lambda: None)
    await db.create_project("p1", "P", role="ROLE")
    await db.set_steward("p1", charter=CHARTER)
    await db.create_session("s1", "p1", "S", kind=kind)
    for name in disabled:
        await db.set_toggle("p1", "tool", name, False)
    work = None
    if files is not None:
        work = tmp_path / "w"
        work.mkdir()
        for rel, body in files.items():
            (work / rel).parent.mkdir(parents=True, exist_ok=True)
            (work / rel).write_text(body)
        await db.set_session_working_dir("s1", str(work))
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    if skill:
        store.save_skill(Skill(name="Deploy", description="d", body="rsync", tier="project"))
    if tree is not None:                # one task for a plan run to execute
        from glyph.knowledge.blueprint import BlueprintStore, TaskNode, resolve_blueprint_base
        BlueprintStore(resolve_blueprint_base(str(work), str(store.project_dir), "s1")).write_node(
            "s1", TaskNode(id="01", title=tree, body=tree))

    def factory(store=None, disabled=None, *, project_id=None):
        return _registry(monkeypatch, disabled)

    llm = llm if llm is not None else _Recording()
    seen: list[dict] = []
    eng = Engine(db=db, llm_factory=lambda model=None: llm, registry_factory=factory,
                 store_factory=lambda pid: store, broadcast=seen.append,
                 reflect_enabled=lambda: False, verify_enabled=lambda: verify,
                 llm_settings=dict(settings or {}))
    eng.start()
    await eng.enqueue("s1", "p1", text, deep_research=deep_research, run_mode=run_mode)
    await eng.resume()
    await eng.queue_idle()
    if deep_research:                   # the caller's stand-in for the research orchestration
        return None
    assert llm.calls, "the run made no model call"
    bill = next(d for d in seen if d.get("type") == "context_usage")["bill"]
    names = [r["name"] for r in bill if not r["name"].startswith("tools:") and r["name"] != "history"]
    return llm.calls[0][0], llm.calls[0][1], names, (str(work) if work else "")


CORE = set(TOP_LEVEL_CORE)


@pytest.mark.parametrize("case, kw, extra, contributors", [
    ("none", {}, set(), ["persona", "project_role", "charter", "no_workdir"]),
    ("work_dir", {"files": {"package.json": "{}"}}, {"code_search"},
     ["persona", "project_role", "charter", "project_map", "workdir", "code_search_hint"]),
    ("godot", {"files": {"project.godot": ""}},
     {"code_search", "godot", "fennara_scene", "mcp_search", "mcp_call"},
     ["persona", "project_role", "fennara_preflight", "charter", "project_map", "workdir",
      "code_search_hint"]),
    ("godot on fennara", {"files": {"project.godot": "", "addons/fennara/plugin.cfg": ""},
                          "fennara": True, "settings": {"godot_backend": "fennara"}},
     {"code_search", "godot", "fennara_scene", "mcp_search", "mcp_call"},
     ["persona", "project_role", "engine_hint", "charter", "project_map", "workdir",
      "code_search_hint"]),
    ("godot on the cli", {"files": {"project.godot": ""}, "settings": {"godot_backend": "cli"}},
     {"code_search", "godot", "fennara_scene", "mcp_search", "mcp_call"},
     ["persona", "project_role", "charter", "project_map", "workdir", "code_search_hint"]),
    # `skills` is shown because the Unreal hint cites it (`skills`), as it was before
    ("another engine", {"text": "add a jump to my unreal engine level"},
     {"mcp_search", "mcp_call", "skills"},
     ["persona", "project_role", "engine_hint", "charter", "no_workdir"]),
    ("user skills", {"skill": True}, {"skills"},
     ["persona", "project_role", "charter", "no_workdir", "skills_hint"]),
    ("a disabled tool stays absent", {"files": {"package.json": "{}"}, "disabled": ("code_search",)},
     set(), ["persona", "project_role", "charter", "project_map", "workdir", "code_search_hint"]),
])
async def test_the_engine_exposes_and_says_what_it_did_before(db, tmp_path, monkeypatch, case, kw,
                                                               extra, contributors):
    _system, shown, names, _work = await _run(db, tmp_path, monkeypatch, **kw)
    assert shown == CORE | extra, case
    assert names == contributors, case


async def test_run_kinds_keep_their_own_rules(db, tmp_path, monkeypatch):
    """Review/explore/findings/github are run KINDS, not plugins — their rules stay in the engine."""
    _s, shown, _n, _w = await _run(db, tmp_path, monkeypatch, kind="github",
                                   settings={"github_bot_token": "x"})
    assert shown == CORE | {"github"}


async def test_explore_keeps_its_own_rules(db, tmp_path, monkeypatch):
    _s, shown, _n, _w = await _run(db, tmp_path, monkeypatch, kind="explore", files={"a.txt": ""})
    assert shown == {"clarify", "code_search", "files", "find_tool", "preview", "python", "search",
                     "shell"}


def _norm(text: str) -> str:
    text = text.strip()
    if text.endswith("/no_think"):
        text = text[: -len("/no_think")].strip()
    return re.sub(r"\n\s*\n", "\n\n", text)


async def test_a_godot_prompt_says_the_same_words_in_the_same_order(db, tmp_path, monkeypatch):
    from glyph.agent.engine import build_workdir_note
    from glyph.agent.engine_detect import engine_role_hint
    from glyph.agent.repo_digest import project_headline
    from glyph.plugins.godot.provision import preflight_message
    system, _shown, _names, work = await _run(
        db, tmp_path, monkeypatch, files={"project.godot": "", "addons/fennara/plugin.cfg": ""},
        fennara=True, settings={"godot_backend": "fennara"})
    hint = engine_role_hint("godot", "fennara", work, fennara_installed=True)
    assert hint.strip()
    pf = preflight_message(work, launcher="/x/fennara-mcp", mode="fennara")
    expected = "\n\n".join(p for p in [
        SYSTEM_PERSONA, "ROLE", hint, pf, CHARTER_TEXT,
        "Project map (use this as a starting point — no need to re-survey the structure):\n"
        + project_headline(work, parts=[]),
        build_workdir_note(work, parts=[]).strip(),
        "In large projects, use `code_search` to quickly find relevant code rather than listing "
        "whole directories.",
    ] if p and p.strip())
    assert _norm(system) == _norm(expected)


async def test_a_plain_run_with_every_plugin_off_is_the_kernel_core_within_budget(db, tmp_path,
                                                                                  monkeypatch):
    """Law 8's test: with every plugin off, Glyph is a chat with its core tools."""
    from tests.backend.test_prompt_budget import _first_call
    system, schemas, _bill = await _first_call(db, tmp_path, monkeypatch)
    assert {s["function"]["name"] for s in schemas} == CORE
    assert "find_tool" in CORE
    total = len(system) // 4 + sum(len(json.dumps(s)) // 4 for s in schemas)
    assert total <= BUDGET - MARGIN, total


async def test_with_no_plugins_declared_at_all_full_evidence_still_gets_only_the_kernel(
        db, tmp_path, monkeypatch):
    """The HONEST law-8 test (I4): the weaker one above drives a run with NO evidence, so it could
    not have caught a leak that only shows up when evidence exists — which is exactly how one did:
    the kernel's OWN working-dir note cited `code_search` in plain text, so a plain run with every
    PLUGIN removed still paid for that schema, because the citation was never the code plugin's to
    begin with. Deleting every declaration and handing the run every kind of evidence at once
    (Godot project, a user skill, a work directory) is the only run that
    could have shown it: with nothing declared, NOTHING beyond the kernel may be exposed or said,
    however much evidence exists to activate it."""
    from glyph.plugins import builtin
    monkeypatch.setattr(builtin, "PLUGINS", ())
    _system, shown, _names, _work = await _run(
        db, tmp_path, monkeypatch, files={"project.godot": ""}, skill=True)
    assert shown == CORE, sorted(shown - CORE)
    assert len(shown) == 4


async def test_with_no_plugin_declared_glyph_is_a_chat_with_four_tools(db, tmp_path, monkeypatch):
    """Law 8's claim, in tokens: with no plugin at all, a plain chat is shown read/edit (`files`),
    run (`shell`), find a tool (`find_tool`) and ask (`clarify`) — and pays for nothing else.

    No plugin DECLARED, which is an upper bound on "every declared plugin inactive": with no
    declarations the `absent_when_off` tools (release_gap, whole_system) are registered again and
    named in find_tool's listing, so this prompt is a few tokens longer than a plain chat's."""
    from glyph.plugins import builtin
    from tests.backend.test_prompt_budget import _first_call, _format_bill
    monkeypatch.setattr(builtin, "PLUGINS", ())
    system, schemas, bill = await _first_call(db, tmp_path, monkeypatch)
    names = {s["function"]["name"] for s in schemas}
    system_toks = len(system) // 4
    schema_toks = sum(len(json.dumps(s)) // 4 for s in schemas)
    print(f"\nthe kernel: system {system_toks} + {len(schemas)} schemas {schema_toks} = "
          f"{system_toks + schema_toks}\n" + _format_bill(bill))
    assert names == {"files", "shell", "find_tool", "clarify"}
    assert len(schemas) == 4
    assert schema_toks <= KERNEL_SCHEMAS, schema_toks
    assert system_toks + schema_toks <= KERNEL_BUDGET - MARGIN, system_toks + schema_toks


async def test_a_declared_plugin_is_composed_into_the_run(db, tmp_path, monkeypatch):
    """The engine asks the declarations — it does not keep its own copy of the rules."""
    from glyph.plugins import builtin
    extra = Plugin(name="probe", purpose="p", avoid_when="a", slot="after_role",
                   needs=_always(lambda f: True), tools=lambda r, f: ["python"],
                   contributors=lambda f: [("probe_note", "The probe says hello.")])
    monkeypatch.setattr(builtin, "PLUGINS", builtin.PLUGINS + (extra,))
    system, shown, names, _w = await _run(db, tmp_path, monkeypatch)
    assert "python" in shown
    assert names[:4] == ["persona", "project_role", "probe_note", "charter"]
    assert "The probe says hello." in system


# ---- every registry of a run gets the plugins' evidence, not only the main one -------------------

def _delegate(task: str, playbook: str) -> AssistantTurn:
    from glyph.agent.llm import ToolCall
    return AssistantTurn(content="", tool_calls=[ToolCall(
        "c1", "delegate", json.dumps({"task": task, "playbook": playbook}))])


async def test_a_delegated_sub_agent_of_a_godot_run_gets_this_projects_fennara_tools(db, tmp_path,
                                                                                     monkeypatch):
    llm = _Recording([_delegate("add a jump", "implement")])
    await _run(db, tmp_path, monkeypatch, files={"project.godot": ""}, llm=llm)
    main, sub = llm.calls[0][1], llm.calls[1][1]
    # `delegate` is one find_tool away now; called by name it still runs (loop.py), and the second
    # call IS the sub-agent.
    assert "delegate" not in main and "delegate" not in sub
    assert {"godot", "fennara_scene", "code_search", "mcp_search", "mcp_call"} <= sub
    assert "other_scene" not in sub                            # another project's server, never


async def test_a_research_sub_question_gets_the_projects_skills(db, tmp_path, monkeypatch):
    llm = _Recording([_delegate("find out how deploys work", "research")])
    await _run(db, tmp_path, monkeypatch, files={"a.txt": ""}, skill=True, llm=llm)
    sub = llm.calls[1][1]
    assert "delegate" not in sub
    assert {"skills", "code_search"} <= sub


async def test_a_deep_research_sub_question_reads_and_nothing_more(db, tmp_path, monkeypatch):
    """Deep research builds each sub-question's registry from the run's evidence, then locks it to
    the read-only allow-list a research delegate has (engine.lock_read_only): researchers run
    several at once, so a plugin's tools that act (the Godot CLI, Fennara's editor, an MCP call)
    are removed — reading ones stay. Its own deny set drops `skills` too."""
    from glyph.agent import research
    shown: list[set[str]] = []

    async def fake_deep_research(*_a, registry_factory, **_kw):
        shown.append({s["function"]["name"] for s in registry_factory().schemas()})
    monkeypatch.setattr(research, "deep_research", fake_deep_research)
    await _run(db, tmp_path, monkeypatch, files={"project.godot": ""}, skill=True,
               deep_research=True)
    assert shown, "the research orchestration was never reached"
    assert {"code_search"} <= shown[0]
    assert not ({"godot", "fennara_scene", "mcp_search", "mcp_call", "other_scene", "skills"}
                & shown[0])


async def test_a_plan_leaf_of_a_godot_run_gets_this_projects_fennara_tools(db, tmp_path, monkeypatch):
    llm = _Recording()
    await _run(db, tmp_path, monkeypatch, files={"project.godot": ""}, llm=llm,
               run_mode="execute_plan", tree="Add a jump to the player")
    leaf = [tools for (system, tools), asked in zip(llm.calls, llm.asked)
            if "Add a jump to the player" in system + asked and "delegate" not in tools]
    assert leaf, ("the leaf never ran", [sorted(t) for _s, t in llm.calls])
    assert {"godot", "fennara_scene", "code_search", "mcp_search", "mcp_call"} <= leaf[0]
    assert "other_scene" not in leaf[0]


async def test_the_judge_of_godot_work_is_shown_the_godot_tools(db, tmp_path, monkeypatch):
    """The main run writes a file; before it may finish, the verifier judges — through the tools
    the godot plugin gives a judge."""
    from glyph.agent.engine import VERIFIER_CORE
    from glyph.agent.llm import ToolCall
    write = AssistantTurn(content="", tool_calls=[ToolCall("w1", "files", json.dumps(
        {"action": "write", "path": "player.gd", "content": "extends Node\n"}))])
    llm = _Recording([write], last="GODKENDT\nall green")
    await _run(db, tmp_path, monkeypatch, files={"project.godot": ""}, llm=llm)
    judged = [tools for system, tools in llm.calls if "clarify" not in tools]   # a judge never asks
    assert judged, [sorted(t) for _s, t in llm.calls]
    verifier = judged[0]
    assert {"godot", "fennara_scene"} <= verifier
    assert "other_scene" not in verifier and "mcp_search" not in verifier
    assert verifier <= set(VERIFIER_CORE) | {"godot", "fennara_scene"}


async def test_the_default_godot_backend_without_fennara_says_so_word_for_word(db, tmp_path,
                                                                                monkeypatch):
    """godot_backend defaults to "both"; with no Fennara on the machine the preflight tells the run
    to use the CLI actions — the exact sentence the old inline code produced."""
    from glyph.agent.engine import build_workdir_note
    from glyph.agent.repo_digest import project_headline
    system, _shown, names, work = await _run(db, tmp_path, monkeypatch, files={"project.godot": ""})
    preflight = ("Fennara is not installed on this machine, so the Fennara MCP tools are "
                 "unavailable — use `godot check` / `run` / `script` / `info` / `render` "
                 "instead. (For the live-editor loop, install Fennara and run "
                 "`fennara install` in the project directory.)")
    assert names[:4] == ["persona", "project_role", "fennara_preflight", "charter"]
    expected = "\n\n".join(p for p in [
        SYSTEM_PERSONA, "ROLE", preflight, CHARTER_TEXT,
        "Project map (use this as a starting point — no need to re-survey the structure):\n"
        + project_headline(work, parts=[]),
        build_workdir_note(work, parts=[]).strip(),
        "In large projects, use `code_search` to quickly find relevant code rather than listing "
        "whole directories.",
    ] if p and p.strip())
    assert _norm(system) == _norm(expected)


# ---- the contract, fix round 1 -------------------------------------------------------------------

def test_run_facts_hash_and_compare_as_evidence():
    """No raw `settings` dict any more (M1) — every field is a plain derived value, so two facts
    with the same evidence hash and compare equal, and hashability itself needs no exclusion."""
    assert hash(RunFacts()) == hash(RunFacts())
    assert hash(RunFacts(engine="godot")) == hash(RunFacts(engine="godot"))
    assert RunFacts(engine="godot") == RunFacts(engine="godot")
    assert RunFacts(engine="godot") != RunFacts(engine="unreal")


def test_a_plugin_without_a_slot_has_no_words(monkeypatch):
    everything = RunFacts(project_id="p1", engine="unreal", work_dir="/w", user_skills=True,
                          registered=frozenset({"skills", "image", "browser"}),
                          github_credential=True, image_gen_on=True)
    for p in plugins.declared():
        if p.slot is None:
            assert p.contributors(everything) == [], p.name
    assert {p.name for p in plugins.declared() if p.slot is None} == {"github", "images", "browser",
                                                                     "release_gap", "business_picture", "product_check",
                                                                     "whole_system", "memory"}


def test_declared_reads_the_live_declarations(monkeypatch):
    from glyph.plugins import builtin
    extra = Plugin(name="probe", purpose="p", avoid_when="a", needs=_always(lambda f: True),
                   tools=lambda r, f: [])
    monkeypatch.setattr(builtin, "PLUGINS", builtin.PLUGINS + (extra,))
    assert [p.name for p in plugins.declared()][-1] == "probe"


# ---- the four-tool kernel: what left the core, and the memory plugin -----------------------------

async def test_a_hidden_delegate_called_by_name_still_runs_the_sub_agent(db, tmp_path, monkeypatch):
    """`delegate` is not shown, but a call to it by name is dispatched (loop.py) — the sub-agent
    runs, with this project's Godot tools."""
    llm = _Recording([_delegate("add a jump", "implement")])
    await _run(db, tmp_path, monkeypatch, files={"project.godot": ""}, llm=llm)
    assert "delegate" not in llm.calls[0][1]
    # The sub-agent's call is the one asked its task — not call 2: the delegate returns at once
    # (background, 9/10), so the main run's next turn can be asked first.
    sub = [i for i, text in enumerate(llm.asked) if text.startswith("add a jump")]
    assert sub, "the sub-agent never ran"
    assert {"godot", "fennara_scene"} <= llm.calls[sub[0]][1]


@pytest.mark.parametrize("tree, shown_too", [("Add a jump", True), (None, False)])
async def test_a_session_with_a_task_tree_still_shows_plan_project(db, tmp_path, monkeypatch, tree,
                                                                   shown_too):
    _s, shown, _n, _w = await _run(db, tmp_path, monkeypatch, files={"a.txt": ""}, tree=tree)
    assert ("plan_project" in shown) is shown_too


@pytest.mark.parametrize("text", [
    "remember that we deploy on Fridays", "Always run the tests first", "never push to main",
    "From now on use tabs", "Husk at køre testene", "fra nu af skal du bruge tabs",
    "Glyph, remember: tabs", "ALDRIG på main", "altid tests først", "fremover: tabs"])
def test_asks_for_rule(text):
    from glyph.plugins.facts import asks_for_rule
    assert asks_for_rule(text)


@pytest.mark.parametrize("text", ["fix the login bug", "hello", "what does this function do",
                                  "the rememberance page", "nevertheless, continue", ""])
def test_a_message_without_a_rule_asks_for_none(text):
    from glyph.plugins.facts import asks_for_rule
    assert not asks_for_rule(text)


@pytest.mark.parametrize("text, shown_too", [("always use tabs", True), ("hello", False)])
async def test_a_rule_giving_message_shows_remember_and_a_plain_one_does_not(db, tmp_path, monkeypatch,
                                                                              text, shown_too):
    _s, shown, _n, _w = await _run(db, tmp_path, monkeypatch, text=text)
    assert ("remember" in shown) is shown_too


async def test_a_sub_agent_of_a_rule_giving_run_never_gets_remember(db, tmp_path, monkeypatch):
    llm = _Recording([_delegate("add a jump", "implement")])
    await _run(db, tmp_path, monkeypatch, files={"project.godot": ""}, text="always use tabs", llm=llm)
    i = next(i for i, text in enumerate(llm.asked) if text.startswith("add a jump"))
    main, sub = llm.calls[0][1], llm.calls[i][1]
    assert "remember" in main
    assert "remember" not in sub


def test_the_memory_price_is_the_remember_schema(monkeypatch):
    memory = next(p for p in plugins.PLUGINS if p.name == "memory")
    reg = _registry(monkeypatch)
    schema = len(json.dumps(reg.get("remember").json_schema())) // 4
    assert plugins.price(memory, reg, RunFacts(asks_rule=True)) == schema
    assert plugins.price(memory, reg, RunFacts()) == 0
    assert memory.why_inactive(RunFacts()) == "shown only with a message that asks Glyph to keep a rule"


def test_a_top_level_only_plugin_brings_nothing_to_a_sub_registry(monkeypatch):
    reg = _registry(monkeypatch)
    facts = RunFacts(asks_rule=True)
    assert "remember" in plugins.evidence_tools(reg, facts)
    assert "remember" not in plugins.evidence_tools(reg, facts, top_level=False)
