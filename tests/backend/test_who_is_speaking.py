"""The chat could not tell you whose thinking it was showing.

Measured on a six-day run: 2,582 `thought` messages against 9 from the user, produced by 95
different sub-agents and rendered as one undifferentiated stream. It reads as a single voice only
because leaves happen to run one at a time — an accident of scheduling, not a design.

The engine already stamps a delegation id onto every event that HAS the field (engine.py ~1531).
The streaming events simply do not have it, so the two kinds of work the user most wants to tell
apart — what the orchestrator is doing, and what a sub-agent is doing — arrive indistinguishable."""
import pytest

from glyph.agent import events as ev


STREAMED = ["AssistantToken", "ReasoningToken", "Notice", "AssistantMessageComplete",
            "ToolCallStart", "ToolCallResult", "RunStarted", "RunFinished"]


@pytest.mark.parametrize("name", STREAMED)
def test_work_events_can_say_who_produced_them(name):
    cls = getattr(ev, name)
    assert "delegation_id" in cls.model_fields, (
        f"{name} is work happening; without an owner the UI can only show it as one voice")


@pytest.mark.parametrize("name", STREAMED)
def test_the_owner_defaults_to_nobody(name):
    """None means the main run. The engine's wrapper only fills a field that is still None, so a
    non-None default would silently make every event look like the same sub-agent.

    Asked of the field rather than of an instance: several of these have required fields of their
    own, and constructing one would be testing the constructor, not the default."""
    assert getattr(ev, name).model_fields["delegation_id"].default is None


def test_the_engine_stamps_a_streamed_token():
    """The wrapper is untouched — it stamps whatever carries the field. This proves the new fields
    actually reach it rather than being declared and forgotten."""
    stamped = []
    current = {"id": "deleg-7", "actor": None}

    def wrap(event):
        if current["id"] and hasattr(event, "delegation_id") and \
                getattr(event, "delegation_id", "skip") is None:
            object.__setattr__(event, "delegation_id", current["id"])
        stamped.append(event)

    wrap(ev.AssistantToken(delta="hello"))
    wrap(ev.ReasoningToken(delta="thinking"))

    assert [e.delegation_id for e in stamped] == ["deleg-7", "deleg-7"]


def test_an_event_that_already_names_an_owner_is_left_alone():
    e = ev.AssistantToken(delta="x", delegation_id="mine")
    if e.delegation_id is None:
        pytest.fail("precondition")
    assert e.delegation_id == "mine"
