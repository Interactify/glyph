import pytest_asyncio

from glyph.agent.compaction import compress_session, make_title, needs_compression
from glyph.agent.llm import AssistantTurn
from glyph.persistence.db import Database


class OneShotLLM:
    def __init__(self, content):
        self.content = content

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        return AssistantTurn(content=self.content, tool_calls=[])


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    await d.create_project("p1", "P")
    await d.create_session("s1", "p1", "S")
    try:
        yield d
    finally:
        await d.close()


def test_needs_compression():
    assert needs_compression(900, 1000, threshold=0.8) is True
    assert needs_compression(500, 1000, threshold=0.8) is False


async def test_compress_folds_old_into_summary_and_keeps_recent(db):
    for i in range(6):
        await db.add_message(f"u{i}", "s1", "user", f"msg {i}")
        await db.add_message(f"a{i}", "s1", "assistant", f"reply {i}")

    summary = await compress_session(db, "s1", OneShotLLM("CONDENSED SUMMARY"), keep_recent=2)
    assert summary == "CONDENSED SUMMARY"

    msgs = await db.get_messages("s1")
    roles = [m["role"] for m in msgs]
    assert roles.count("summary") == 1
    # Nothing the person can read is deleted: compression used to delete the folded rows, so they
    # vanished from the conversation as well as from the prompt. They are marked instead.
    convo = [m for m in msgs if m["role"] in ("user", "assistant")]
    assert len(convo) == 12
    live = [m for m in convo if not m.get("folded")]
    assert [m["content"] for m in live] == ["msg 5", "reply 5"]


async def test_the_model_sees_the_summary_and_the_recent_turns_only(db):
    from glyph.agent.engine import Engine
    for i in range(6):
        await db.add_message(f"u{i}", "s1", "user", f"msg {i}", seq=2 * i)
        await db.add_message(f"a{i}", "s1", "assistant", f"reply {i}", seq=2 * i + 1)
    await compress_session(db, "s1", OneShotLLM("CONDENSED SUMMARY"), keep_recent=2)
    await db.add_message("u6", "s1", "user", "now", seq=20)
    eng = Engine.__new__(Engine)
    eng.db, eng._llm_settings = db, {}
    eng.broadcast = lambda *_a, **_k: None
    history = await eng._build_history("s1", None, limit=1_000_000, large=True)
    assert history[0]["role"] == "system" and "CONDENSED SUMMARY" in history[0]["content"]
    assert [m["content"] for m in history[1:]] == ["msg 5", "reply 5"]


async def test_a_second_compression_folds_the_first_summary_too(db):
    for i in range(8):
        await db.add_message(f"u{i}", "s1", "user", f"msg {i}", seq=2 * i)
        await db.add_message(f"a{i}", "s1", "assistant", f"reply {i}", seq=2 * i + 1)
    await compress_session(db, "s1", OneShotLLM("FIRST"), keep_recent=4)
    await compress_session(db, "s1", OneShotLLM("SECOND"), keep_recent=2)
    live = [m for m in await db.get_messages("s1") if m["role"] == "summary" and not m.get("folded")]
    assert [m["content"] for m in live] == ["SECOND"]


async def test_make_title_strips_quotes_and_trims():
    title = await make_title("deploy the webshop to prod", OneShotLLM('"Deployment af webshop"'))
    assert title == "Deployment af webshop"


async def test_compress_is_noop_when_short(db):
    await db.add_message("u0", "s1", "user", "hi")
    result = await compress_session(db, "s1", OneShotLLM("X"), keep_recent=4)
    assert result is None
    assert len(await db.get_messages("s1")) == 1


async def test_a_branch_keeps_what_was_folded_folded(db):
    for i in range(6):
        await db.add_message(f"u{i}", "s1", "user", f"msg {i}", seq=2 * i)
        await db.add_message(f"a{i}", "s1", "assistant", f"reply {i}", seq=2 * i + 1)
    await compress_session(db, "s1", OneShotLLM("CONDENSED"), keep_recent=2)
    last = (await db.get_messages("s1"))[-1]["id"]
    await db.branch_session("s1", last, "s2", "Branch")
    rows = await db.get_messages("s2")
    assert sum(1 for m in rows if m["role"] in ("user", "assistant") and not m.get("folded")) == 2
