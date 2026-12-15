import pytest

from glyph.agent.llm import AssistantTurn
from glyph.knowledge.curator import REFLECTION_SYSTEM, reflect_and_save
from glyph.knowledge.store import KnowledgeStore


class OneShotLLM:
    def __init__(self, content):
        self.content = content

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        return AssistantTurn(content=self.content, tool_calls=[])


class CapturingLLM:
    def __init__(self):
        self.messages = None

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.messages = messages
        return AssistantTurn(content='{"skills":[],"memory":[]}', tool_calls=[])


@pytest.fixture
def store(tmp_path):
    return KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))


async def test_lesson_hint_is_added_to_reflection_prompt(store):
    llm = CapturingLLM()
    await reflect_and_save([{"role": "user", "content": "x"}], llm, store,
                           lesson_hint="IMPORTANT: Verification REJECTED the work")
    system = next(m for m in llm.messages if m["role"] == "system")
    assert "Verification REJECTED" in system["content"]


async def test_curator_does_not_resave_a_builtin_named_skill(store):
    # The curator must not write a learned copy of a builtin (builtins are canonical and can't be
    # improved in place) — otherwise it shadows the builtin and the skill shows up twice.
    builtin_name = next(s.name for s in store.list_skills() if s.tier == "builtin")
    reply = ('{"skills":[{"name":"%s","description":"d","body":"b","tier":"project"}],'
             '"memory":[]}') % builtin_name
    saved = await reflect_and_save([{"role": "user", "content": "x"}], OneShotLLM(reply), store)
    assert builtin_name not in saved["skills"]
    learned = [s for s in store.list_skills() if s.tier == "project" and s.name == builtin_name]
    assert learned == []


async def test_reflection_saves_skill_and_memory(store):
    reply = (
        '```json\n'
        '{"skills":[{"name":"Deploy site","description":"how to deploy",'
        '"body":"rsync -az dist/ host:/var/www","tier":"project"}],'
        '"memory":[{"fact":"Prod host is web1.example.com","tier":"global"}]}\n'
        '```'
    )
    transcript = [
        {"role": "user", "content": "deploy the site"},
        {"role": "assistant", "content": "done"},
    ]
    saved = await reflect_and_save(transcript, OneShotLLM(reply), store)

    skills = store.list_skills()
    assert any(s.name == "Deploy site" and s.tier == "project" for s in skills)
    # auto-learning is project-scoped now: even a 'global' fact lands in the project tier,
    # so one project's lessons don't bleed into every other project's context
    assert "Prod host is web1.example.com" in store.read_memory()["project"]
    assert "Prod host is web1.example.com" not in store.read_memory()["global"]
    assert "Deploy site" in saved["skills"]
    assert "Prod host is web1.example.com" in saved["memory"]


async def test_reflection_prompt_lists_existing_skills(store):
    from glyph.knowledge.models import Skill

    store.save_skill(Skill(name="Deploy site", description="how to deploy",
                           body="rsync ...", tier="project"))
    llm = CapturingLLM()
    await reflect_and_save([{"role": "user", "content": "x"}], llm, store)
    system = next(m for m in llm.messages if m["role"] == "system")
    assert "Deploy site" in system["content"]


async def test_reflection_with_nothing_to_save(store):
    saved = await reflect_and_save(
        [{"role": "user", "content": "hi"}],
        OneShotLLM('{"skills":[],"memory":[]}'),
        store,
    )
    assert [s for s in store.list_skills() if s.tier != "builtin"] == []
    assert saved == {"skills": [], "memory": [], "replaced": []}


async def test_reflection_tolerates_unparseable_reply(store):
    saved = await reflect_and_save(
        [{"role": "user", "content": "x"}],
        OneShotLLM("I have nothing structured to add."),
        store,
    )
    assert [s for s in store.list_skills() if s.tier != "builtin"] == []
    assert saved == {"skills": [], "memory": [], "replaced": []}


async def test_reflection_saves_skills_as_agent_origin(store):
    reply = '{"skills":[{"name":"Deploy","description":"d","body":"b","tier":"project"}],"memory":[],"used_skills":[]}'
    saved = await reflect_and_save(
        [{"role": "user", "content": "x"}],
        OneShotLLM(reply),
        store,
    )
    skill = next(s for s in store.list_skills() if s.name == "Deploy")
    assert skill.origin == "agent"


async def test_reflection_touches_used_skills(store):
    from glyph.knowledge.models import Skill

    store.save_skill(
        Skill(name="Existing", description="d", body="b", tier="project", origin="agent"),
        now="2026-06-01T00:00:00Z",
    )
    reply = '{"skills":[],"memory":[],"used_skills":["Existing","Ghost"]}'
    await reflect_and_save(
        [{"role": "user", "content": "x"}],
        OneShotLLM(reply),
        store,
    )
    got = next(s for s in store.list_skills() if s.name == "Existing")
    assert got.last_used != "2026-06-01T00:00:00Z"


async def test_reflection_system_includes_the_project_role(store):
    llm = CapturingLLM()
    await reflect_and_save([{"role": "user", "content": "x"}], llm, store,
                           role="Projekt: fintech-mobilapp med OAuth.")
    system = next(m for m in llm.messages if m["role"] == "system")
    assert "fintech-mobilapp" in system["content"]


def test_reflection_system_no_longer_offers_a_path_as_a_fact_example():
    # A project's root/working-dir path is run-specific (the project can be rebuilt in a
    # different folder later) — the prompt must not invite the model to save it as a fact.
    assert "a path" not in REFLECTION_SYSTEM


def test_reflection_system_excludes_project_path_facts():
    assert "root" in REFLECTION_SYSTEM.lower()
    assert "run-specific" in REFLECTION_SYSTEM.lower()
    assert "do not save" in REFLECTION_SYSTEM.lower() or "do not save this project" in REFLECTION_SYSTEM.lower()


async def test_reflection_drops_a_fact_matching_the_session_work_dir(store):
    # The exact bug: a previous run's project-root path bled into a later run's memory.
    reply = (
        '{"skills":[],"memory":['
        '{"fact":"Project root directory: /Users/alice/web/gta-clone","tier":"project"},'
        '{"fact":"User prefers concise commit messages","tier":"project"}]}'
    )
    saved = await reflect_and_save(
        [{"role": "user", "content": "x"}], OneShotLLM(reply), store,
        work_dir="/Users/alice/web/gta-clone",
    )
    assert "User prefers concise commit messages" in saved["memory"]
    assert not any("gta-clone" in f for f in saved["memory"])
    mem = store.read_memory()
    assert not any("gta-clone" in f for f in mem["project"])
    assert any("concise commit messages" in f for f in mem["project"])


async def test_reflection_drops_a_project_path_fact_even_without_a_known_work_dir(store):
    # Deterministic backstop: recognizable "<project-root-ish key>: /abs/path" shape is dropped
    # even when the current session's work_dir isn't passed in (defensive-in-depth).
    reply = (
        '{"skills":[],"memory":['
        '{"fact":"Working directory: /home/alice/old-project","tier":"project"},'
        '{"fact":"Prod host is web1.example.com","tier":"project"}]}'
    )
    saved = await reflect_and_save([{"role": "user", "content": "x"}], OneShotLLM(reply), store)
    assert "Prod host is web1.example.com" in saved["memory"]
    assert not any("old-project" in f for f in saved["memory"])


async def test_reflection_keeps_facts_about_locations_inside_the_project(store):
    # The filter must only catch declarations of the project's OWN root/working dir — not
    # legitimate "where X lives inside the project" facts the curator prompt says to keep.
    reply = (
        '{"skills":[],"memory":['
        '{"fact":"Project config path: /etc/nginx/app.conf","tier":"project"},'
        '{"fact":"Project database location: /var/lib/postgresql/data","tier":"project"},'
        '{"fact":"The credential file lives in the project secrets directory: '
        '/Users/x/secrets/creds.json","tier":"project"}]}'
    )
    saved = await reflect_and_save([{"role": "user", "content": "x"}], OneShotLLM(reply), store)
    assert "Project config path: /etc/nginx/app.conf" in saved["memory"]
    assert "Project database location: /var/lib/postgresql/data" in saved["memory"]
    assert any("creds.json" in f for f in saved["memory"])




async def test_reflection_prompt_lists_what_is_already_remembered(store):
    # The curator was shown the existing skills but not the existing memory, so every run
    # re-stated the same lesson in slightly different words and it piled up as new facts.
    store.append_memory("npm install in acme-api needs --legacy-peer-deps", "project")
    store.append_memory("Reply to the user in Danish", "global")
    llm = CapturingLLM()
    await reflect_and_save([{"role": "user", "content": "x"}], llm, store)
    system = next(m for m in llm.messages if m["role"] == "system")["content"]
    assert "--legacy-peer-deps" in system
    assert "Reply to the user in Danish" in system


# ── a correction replaces what was remembered ────────────────────────────────────────────────────
# Memory was append-only: a fact the person later corrected ("/login is the SSO flow" — it is the
# SPA login; SSO is /app/login-sso) stayed beside its correction, and both were injected every run.

import json as _json


def _say(**data):
    return OneShotLLM(_json.dumps({"skills": [], "memory": [], **data}))


async def test_reflection_replaces_a_refuted_fact(store):
    store.append_memory("/login is the SSO flow", "project")
    new = "SSO entries are /app/login-sso and /app/login-sso-demant; /login is the SPA login"
    saved = await reflect_and_save([{"role": "user", "content": "x"}],
                                   _say(replaces=[{"old": "/login is the SSO flow", "new": new}]), store)
    facts = store.read_memory()["project"]
    assert new in facts and "/login is the SSO flow" not in facts
    assert saved["replaced"] == ["/login is the SSO flow"]


async def test_replace_with_empty_forgets(store):
    store.append_memory("public_path() moves to storage_path at Laravel 9", "project")
    await reflect_and_save([{"role": "user", "content": "x"}],
                           _say(replaces=[{"old": "public_path() moves to storage_path at Laravel 9", "new": ""}]),
                           store)
    assert store.read_memory()["project"] == []


async def test_replace_of_an_unknown_fact_adds_nothing(store):
    store.append_memory("the queue runs on redis", "project")
    saved = await reflect_and_save([{"role": "user", "content": "x"}],
                                   _say(replaces=[{"old": "the deploy is on fridays", "new": "it is on mondays"}]),
                                   store)
    assert store.read_memory()["project"] == ["the queue runs on redis"]
    assert saved["replaced"] == []


def test_the_prompt_says_when_to_replace():
    assert '"replaces"' in REFLECTION_SYSTEM and "Never to reword a fact that still holds" in REFLECTION_SYSTEM


def test_replace_memory_matches_a_reworded_fact(store):
    store.append_memory("The SSO flow is served at /login", "global")
    assert store.replace_memory("/login is the SSO flow", "SSO is /app/login-sso", "project") is True
    assert store.read_memory()["global"] == ["SSO is /app/login-sso"]
