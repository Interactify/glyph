"""The post-run reflection tail also hosts the CHARTER auto-save and the user-test
findings filing. It was gated on `any(role == "tool")` — but a model that writes its tool calls as TEXT
never produces role:tool messages (its results are fed back as plain messages by design), so on exactly
those models the charter could never save itself. Observed for real: a finished charter session left
project.goal empty and the charter had to be pasted in by hand."""
from glyph.agent.engine import _used_tools


def test_native_tool_callers_trigger_reflection():
    assert _used_tools([{"role": "assistant", "content": ""}, {"role": "tool", "content": "{}"}])


def test_text_paradigm_runs_also_trigger_reflection():
    """The loop writes promoted calls back as canonical Hermes <tool_call> assistant text."""
    transcript = [
        {"role": "user", "content": "define the charter"},
        {"role": "assistant", "content": '<tool_call>\n{"name": "atlas_read", "arguments": {}}\n</tool_call>'},
        {"role": "user", "content": "OBSERVATION — resultat af atlas_read …"},
        {"role": "assistant", "content": "===CHARTER===\n…\n===END CHARTER==="},
    ]
    assert _used_tools(transcript)


def test_plain_conversation_does_not_trigger_reflection():
    """Trivial Q&A shouldn't pay for a reflection pass."""
    assert not _used_tools([{"role": "user", "content": "hi"},
                            {"role": "assistant", "content": "hello"}])


def test_empty_and_missing_transcripts_are_safe():
    assert not _used_tools([])
    assert not _used_tools(None)


def test_prose_merely_mentioning_the_word_is_not_enough():
    assert not _used_tools([{"role": "assistant", "content": "I would use a tool call here."}])
