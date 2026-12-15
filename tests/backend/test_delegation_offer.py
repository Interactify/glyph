"""`delegate` is offered — its schema and one code-made hint — only when the model server has room
for two or more sub-agents at once AND the person's message is large by its SIZE, never its
punctuation (`message_looks_large`): 60+ words, 3+ list lines, or one sentence listing 4+ items.
A message under 12 words never is."""
import json

import pytest

from glyph import model_servers, plugins
from glyph.knowledge.blueprint import TaskNode, looks_large
from glyph.model_servers import (SERVER_LOAD, ModelServer, background_width, main_spare_slots,
                                  spare_slots)
from glyph.plugins import RunFacts
from glyph.plugins.facts import message_looks_large
from tests.backend.test_plugins import _delegate, _Recording, _registry, _run
from tests.backend.test_prompt_budget import BUDGET, MARGIN, _first_call, _format_bill

#: The reviewer's comma list: a genuinely large request, which the punctuation rule missed.
AUTH = ("Build a full auth system with login, signup, password reset, email verification and an "
        "admin dashboard")
#: Ten parts in one sentence.
AUTH_10 = ("Build the auth system: login, signup, logout, password reset, email verification, "
           "two-factor codes, session expiry, rate limiting, an audit log and an admin dashboard.")
LARGE = AUTH_10


def _srv(parallel):
    return ModelServer("t-spare", "T", "http://t-spare.invalid", "", parallel)


def test_spare_slots_is_parallel_minus_other_runs():
    assert spare_slots(None) == 0 and spare_slots(object()) == 0
    s = _srv(4)
    assert spare_slots(s) == 4
    other = SERVER_LOAD.register_run(s)            # another run's orchestrator on the same server
    try:
        mine = SERVER_LOAD.register_run(s)
        try:
            # Its orchestrator counts, and so does our own: a background sub-agent runs beside it
            # while it keeps calling the same server (11/10).
            assert spare_slots(s) == 2
        finally:
            SERVER_LOAD.release(mine)
    finally:
        SERVER_LOAD.release(other)


def test_a_runs_own_orchestrator_counts_only_on_its_own_server():
    import contextvars
    s, elsewhere = _srv(4), ModelServer("t-spare-b", "B", "http://t-spare-b.invalid", "", 4)

    def in_run(on, body):
        token = SERVER_LOAD.register_run(on)
        try:
            return body()
        finally:
            SERVER_LOAD.release(token)
    assert contextvars.copy_context().run(in_run, s, lambda: spare_slots(s)) == 3
    assert contextvars.copy_context().run(in_run, elsewhere, lambda: spare_slots(s)) == 4
    # Not yet placed (the run does not know its model yet): nothing of `s` is its.
    assert contextvars.copy_context().run(in_run, None, lambda: spare_slots(s)) == 4


def test_background_width_leaves_the_orchestrator_its_slot():
    s = _srv(4)
    assert background_width(s) == 3                         # sub-agents on the run's own server
    assert background_width(s, s) == 3
    assert background_width(s, ModelServer("t-bw", "B", "http://t-bw.invalid", "", 4)) == 4
    assert background_width(_srv(1)) == 1                    # one slot: they take turns with it
    assert background_width(_srv(2)) == 1
    assert background_width(None) == 1 and background_width(object()) == 1
    assert background_width(None, s) == 4                    # orchestrator on no known server


def test_the_main_servers_spare_slots_come_from_the_settings():
    """Outside a run (the plugin listing): the main model's server, as `main_parallel` finds it."""
    assert main_spare_slots({}) == 1                             # the default primary: one slot
    four = model_servers.stored_rows([ModelServer(model_servers.PRIMARY_ID, "Primary",
                                                  "http://t-main-spare.invalid", "", 4)])
    assert main_spare_slots({"model_servers": four}) == 4
    assert main_spare_slots(None) == 0                           # never raises


_SIXTY = " ".join(["word"] * 60)
_LIST = ("Please do these for the release:\n- bump the version number\n- update the changelog\n"
         "- tag the commit and push it")
_LISTE = ("Gør venligst det her før udgivelsen:\n1. hæv versionsnummeret\n2. opdater changelog\n"
          "3. tag commit og push det")


@pytest.mark.parametrize("text, large", [
    # the reviewer's cases, which the punctuation rule got wrong both ways
    ("ok. thanks. bye.", False),
    ("Thanks. That worked. What next?", False),
    ("Tak og farvel og god weekend", False),
    ("Hej. Kan du læse README og fortælle mig hvad projektet gør?", False),
    ("What does loop.py do and how does it relate to engine.py and hooks.py?", False),
    (AUTH, True),
    (AUTH_10, True),
    # Danish equivalents
    ("ok. tak. farvel.", False),
    ("Tak. Det virkede. Hvad nu?", False),
    ("Byg et fuldt login-system med login, tilmelding, nulstilling af adgangskode, "
     "e-mailbekræftelse og et admin-dashboard", True),
    ("Byg login, tilmelding, log ud, nulstilling af adgangskode, e-mailbekræftelse, "
     "to-faktor-koder, sessionsudløb, hastighedsbegrænsning, en revisionslog og et admin-dashboard.",
     True),
    # size alone
    ("hello", False), ("fix the login bug", False), pytest.param(_SIXTY, True, id="60-words"),
    pytest.param(" ".join(["word"] * 59), False, id="59-words"),
    # list lines
    (_LIST, True), (_LISTE, True),
    ("Two things:\n- the header\n- the footer, please, when you have a moment to spare", False),
    # under 12 words never counts, whatever its shape
    ("a, b, c, d, e, f, g", False),
    ("- one\n- two\n- three", False),
    pytest.param("x" * 2000, False, id="one-2000-char-word"),
    # three items in a sentence is not four
    ("Please fix the header, the footer and the sidebar on the settings page today", False),
])
def test_a_message_is_large_by_its_size_not_its_punctuation(text, large):
    assert message_looks_large(text) is large


def test_looks_large_is_unchanged():
    assert looks_large(TaskNode(id="1", title="t", body="x" * 401))
    assert looks_large(TaskNode(id="1", title="t", body="b", acceptance="a. b. c"))
    assert not looks_large(TaskNode(id="1", title="t", body="b", acceptance="a and b"))


_ROOM = dict(registered=frozenset({"delegate"}), spare_slots=3, large_task=True)


@pytest.mark.parametrize("facts, active, why", [
    (RunFacts(**_ROOM), True, ""),
    (RunFacts(**{**_ROOM, "registered": frozenset()}), False,
     "the delegate tool is not available for this run"),
    (RunFacts(**{**_ROOM, "spare_slots": 1}), False,
     "the model server has room for 1 sub-agent at once right now; running parts at the same time needs 2"),
    # 26/9: a short follow-up can carry a large job — the message's size no longer decides
    (RunFacts(**{**_ROOM, "large_task": False}), True, ""),
])
def test_the_offer_is_evidence(facts, active, why):
    p = next(p for p in plugins.PLUGINS if p.name == "delegation")
    assert p.active_when(facts) is active
    assert p.why_inactive(facts) == why


def test_the_hint_names_the_room_and_the_price_is_schema_plus_words(monkeypatch):
    p = next(p for p in plugins.PLUGINS if p.name == "delegation")
    [(name, hint)] = p.contributors(RunFacts(**_ROOM))
    assert hint == ("Independent parts can run at once as background sub-agents (room for 3) — "
                    "start each with delegate, then end your reply to wait for their reports.")
    assert "large" not in hint.lower()                  # it never claims the task is large
    reg = _registry(monkeypatch)
    schema = len(json.dumps(reg.get("delegate").json_schema())) // 4
    price = plugins.price(p, reg, RunFacts(**_ROOM))
    print(f"\ndelegation offer: {price} tokens per turn (schema {schema} + hint {len(hint) // 4})")
    assert price == schema + len(hint) // 4
    # delegate ≈360 + the hint; a guard, not a goal. It was 350 until delegate took a `tasks` list
    # (26/9) — ~60 tokens, paid only in runs that are offered delegate, to make parallel reachable.
    assert price < 425
    assert plugins.price(p, reg, RunFacts()) == 0


async def test_a_large_task_with_room_is_shown_delegate_and_told_why(db, tmp_path, monkeypatch):
    monkeypatch.setattr(model_servers, "spare_slots", lambda server: 3)
    system, shown, names, _w = await _run(db, tmp_path, monkeypatch, text=LARGE)
    assert "delegate" in shown and "delegation_hint" in names
    assert "(room for 3)" in system


async def test_a_short_message_with_room_is_offered_delegate_too(db, tmp_path, monkeypatch):
    """26/9: "shall we make a task tree of it?" (85 characters) carried a four-repository job, and the
    run had no delegate at all."""
    monkeypatch.setattr(model_servers, "spare_slots", lambda server: 3)
    system, shown, names, _w = await _run(db, tmp_path, monkeypatch, text="make a task tree of it?")
    assert "delegate" in shown and "(room for 3)" in system


@pytest.mark.parametrize("text, room", [(LARGE, 1), (LARGE, 0), ("hello", 1)])
async def test_no_room_gets_no_offer(db, tmp_path, monkeypatch, text, room):
    monkeypatch.setattr(model_servers, "spare_slots", lambda server: room)
    system, shown, names, _w = await _run(db, tmp_path, monkeypatch, text=text)
    assert "delegate" not in shown and "delegation_hint" not in names


async def test_a_sub_agent_is_never_offered_delegation(db, tmp_path, monkeypatch):
    monkeypatch.setattr(model_servers, "spare_slots", lambda server: 3)
    llm = _Recording([_delegate("add a jump", "research")])
    await _run(db, tmp_path, monkeypatch, text=LARGE, llm=llm)
    main_system, main_tools = llm.calls[0]
    # The delegate returns at once (background, 9/10): the orchestrator's next call can come before
    # the sub-agent's first, so the sub-agent's call is the one with a system prompt of its own.
    sub_system, sub_tools = next(c for c in llm.calls[1:] if c[0] != main_system)
    assert "delegate" in main_tools and "(room for 3)" in main_system
    assert "(room for 3)" not in sub_system
    assert "delegate" not in sub_tools


async def test_a_plain_chat_with_free_slots_stays_within_budget(db, tmp_path, monkeypatch):
    """With room, 'hello' is offered delegate too (26/9: the size of a message is not the size of
    the job) — and the whole first call still fits the kernel budget."""
    monkeypatch.setattr(model_servers, "spare_slots", lambda server: 3)
    system, schemas, bill = await _first_call(db, tmp_path, monkeypatch)
    total = len(system) // 4 + sum(len(json.dumps(s)) // 4 for s in schemas)
    print(f"\nplain chat with room: {total} tokens (budget {BUDGET - MARGIN})")
    assert "delegate" in {s["function"]["name"] for s in schemas}
    assert total <= BUDGET - MARGIN, _format_bill(bill)


async def test_facts_carry_the_size_and_the_listing_room(db, tmp_path):
    from glyph.knowledge.store import KnowledgeStore
    from glyph.plugins.facts import gather_run_facts
    await db.create_project("p1", "P")
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    f = await gather_run_facts(db, store, project_id="p1", session={"id": "s1"}, settings={},
                               engine="", task_text=LARGE, spare_slots=3)
    assert f.large_task and f.spare_slots == 3
    listing = await gather_run_facts(db, store, project_id="p1", session={"id": "s1"}, settings={},
                                     engine="", task_text="hello")
    assert not listing.large_task and listing.spare_slots < 2      # the default server has one slot


class _OnServer(_Recording):
    """The recording LLM, talking to a model server with `parallel` slots (never contacted)."""

    def __init__(self, parallel):
        super().__init__()
        self.server = ModelServer("t-run-spare", "Run", "http://t-run-spare.invalid", "", parallel)


@pytest.mark.parametrize("run_slots, main_slots, offered", [(4, 1, True), (1, 4, False)])
async def test_the_run_judges_by_its_own_servers_room_not_the_listings(db, tmp_path, monkeypatch,
                                                                       run_slots, main_slots, offered):
    """The listing's facts read the MAIN server's room; a run reads the server it actually talks
    to, known only once its client is built (engine._run, after SERVER_LOAD.place)."""
    main = model_servers.stored_rows([ModelServer(model_servers.PRIMARY_ID, "Primary",
                                                  "http://t-main-room.invalid", "", main_slots)])
    llm = _OnServer(run_slots)
    await _run(db, tmp_path, monkeypatch, text=LARGE, llm=llm, settings={"model_servers": main})
    system, shown = llm.calls[0]
    assert ("delegate" in shown) is offered
    assert ("run at once as background sub-agents" in system) is offered


def test_the_offer_is_the_top_level_runs_alone(monkeypatch):
    """M5: a sub-agent's registry is never given `delegate` by this plugin, even one that holds it
    (the engine's sub-agent registries happen not to — this pins the plugin's own rule)."""
    p = next(p for p in plugins.PLUGINS if p.name == "delegation")
    assert p.top_level_only
    reg = _registry(monkeypatch)
    assert "delegate" in plugins.evidence_tools(reg, RunFacts(**_ROOM), top_level=True)
    assert "delegate" not in plugins.evidence_tools(reg, RunFacts(**_ROOM), top_level=False)
