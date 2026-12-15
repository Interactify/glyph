import asyncio
import inspect
import json
from pathlib import Path

from glyph.agent.llm import AssistantTurn
from glyph.agent.requirements_extract import extract_requirements

RTS = (Path(__file__).parent / "fixtures" / "rts_first_message.txt").read_text(encoding="utf-8")


# The bound exists for a HUNG server, not a slow one. Measured against a real reasoning model
# (GLM-5.3-Flash) on this same RTS message: thinking on timed out at the old 180s bound with 0
# candidates; thinking off took 48s for 38 candidates. 600s leaves headroom on a once-per-project
# call without waiting forever on a server that is truly stuck.
def test_the_default_timeout_is_600_seconds():
    assert inspect.signature(extract_requirements).parameters["timeout"].default == 600.0


class _LLM:
    def __init__(self, payload=None, exc=None, delay=0.0):
        self.payload, self.exc, self.delay, self.prompt = payload, exc, delay, None

    async def complete(self, messages, tools, response_schema=None, **_):
        self.prompt = messages[-1]["content"]
        self.schema = response_schema
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.exc:
            raise self.exc
        return AssistantTurn(content=self.payload if isinstance(self.payload, str)
                             else json.dumps(self.payload), tool_calls=[])


async def test_keeps_cited_requirements_and_drops_invented_ones():
    llm = _LLM({"requirements": [
        {"area": "Codex", "text": "Codex plays unit sounds", "kind": "feature",
         "quote": "Man skal kunne høre lyde der er tilknyttet dem"},
        {"area": "Grafik", "text": "AAA quality", "kind": "quality",
         "quote": "Det skal være i bedste AAA stil"},
        {"area": "Multiplayer", "text": "online play", "kind": "feature",
         "quote": "Spillet skal have online multiplayer"},          # never said
    ]})
    res = await extract_requirements(llm, [RTS])
    assert [c["text"] for c in res.candidates] == ["Codex plays unit sounds", "AAA quality"]
    assert res.rejected == 1 and res.failed == ""
    assert "Man skal kunne høre lyde" in llm.prompt and llm.schema is not None


async def test_timeout_junk_and_errors_fall_back_to_empty():
    for llm in (_LLM({"requirements": []}, delay=5), _LLM("not json at all"),
                _LLM(exc=RuntimeError("down")), _LLM({"requirements": []})):
        res = await extract_requirements(llm, [RTS], timeout=0.05)
        assert res.candidates == [] and res.failed


async def test_rest_mode_keeps_only_done_node_mappings():
    class N:
        def __init__(self, id, status): self.id, self.status, self.title, self.body = id, status, id, ""
    llm = _LLM({"requirements": [
        {"area": "Game", "text": "combat", "kind": "feature",
         "quote": "Man skal samle ressourcer", "done_nodes": ["07-combat-ai", "09-worldmap", "nope"]}]})
    res = await extract_requirements(llm, [RTS], nodes=[N("07-combat-ai", "done"),
                                                        N("09-worldmap", "todo")])
    assert res.candidates[0]["done_nodes"] == ["07-combat-ai"]
    assert "07-combat-ai" in llm.prompt            # the tree is shown to the model in rest mode


async def test_unknown_kind_becomes_feature():
    llm = _LLM({"requirements": [{"area": "X", "text": "t", "kind": "wish",
                                  "quote": "Man skal kunne vælge alle lande i verden"}]})
    res = await extract_requirements(llm, [RTS])
    assert res.candidates[0]["kind"] == "feature"


async def test_many_messages_over_budget_keeps_all_included_whole():
    """Many messages over budget: keep FIRST (states project), then add from most recent backwards."""
    # Create messages with actual content (not spaces that get stripped)
    msgs = ["First message about the project"] + ["Message " + str(i) + " with content " + "x" * 800 for i in range(50)]
    llm = _LLM({"requirements": [
        {"area": "A", "text": "t", "kind": "feature",
         "quote": "First message about the project"},
    ]})
    res = await extract_requirements(llm, msgs)
    prompt = llm.prompt
    # First message is always included
    assert "First message about the project" in prompt
    # Some messages should be left out (truncated > 0)
    assert res.truncated > 0
    # Check that separator count indicates not all messages are included
    included_count = prompt.count("---")
    assert 0 < included_count < 50  # some but not all non-first messages included
    # Verify messages that ARE in the prompt appear verbatim (not cut mid-message)
    for line in prompt.split("---"):
        if "Message" in line and "with content" in line:
            # If a message appears, it should be complete (all x's should be there)
            assert "x" * 800 in line
    assert res.candidates == [{"area": "A", "text": "t", "kind": "feature",
                               "quote": "First message about the project", "done_nodes": []}]


async def test_messages_that_fit_have_truncated_zero():
    """A message list that fits: truncated == 0 and every message is in the prompt."""
    msgs = ["Short msg 1", "Short msg 2", "Short msg 3"]
    llm = _LLM({"requirements": [
        {"area": "A", "text": "t", "kind": "feature",
         "quote": "Short msg 1"},
    ]})
    res = await extract_requirements(llm, msgs)
    prompt = llm.prompt
    assert "Short msg 1" in prompt
    assert "Short msg 2" in prompt
    assert "Short msg 3" in prompt
    assert res.truncated == 0


async def test_single_oversized_message_truncated_with_count():
    """Single message exceeding budget: include first 24000 chars, truncated == 1."""
    oversized = "A" * 30000
    llm = _LLM({"requirements": [
        {"area": "A", "text": "t", "kind": "feature",
         "quote": "A" * 100},  # quote from first 24000 chars
    ]})
    res = await extract_requirements(llm, [oversized])
    # Message is truncated to 24000 chars and included
    assert oversized[:24000] in llm.prompt
    # Not the full message
    assert oversized not in llm.prompt
    # Marked as truncated
    assert res.truncated == 1
    assert res.candidates[0]["text"] == "t"


async def test_done_nodes_as_string_becomes_empty_list():
    """done_nodes returned as a string instead of array becomes []."""
    class N:
        def __init__(self, id, status): self.id, self.status, self.title, self.body = id, status, id, ""
    llm = _LLM({"requirements": [
        {"area": "Game", "text": "combat", "kind": "feature",
         "quote": "Man skal samle ressourcer", "done_nodes": "07-combat-ai"}]})  # string, not list
    res = await extract_requirements(llm, [RTS], nodes=[N("07-combat-ai", "done")])
    # String is rejected, becomes empty list
    assert res.candidates[0]["done_nodes"] == []
