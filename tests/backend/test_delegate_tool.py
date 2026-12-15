from glyph.agent.playbooks import playbook_text, playbook_names
from glyph.builtin.tools import DelegateTool, DelegateArgs


async def test_delegate_runs_subtask_via_runner():
    tool = DelegateTool()

    async def runner(task: str, playbook=None) -> str:
        assert "summarise" in task
        return "the summary"

    tool.runner = runner
    out = await tool.run(DelegateArgs(task="summarise the file"))
    assert out["ok"] is True and out["task"] == "summarise the file" and out["result"] == "the summary"


async def test_delegate_without_runner_is_graceful():
    out = await DelegateTool().run(DelegateArgs(task="anything"))
    assert out["ok"] is False


async def test_delegate_forwards_playbook_to_runner():
    tool = DelegateTool()
    seen = {}

    async def runner(task: str, playbook=None) -> str:
        seen["playbook"] = playbook
        return "ok"

    tool.runner = runner
    out = await tool.run(DelegateArgs(task="build it", playbook="implement"))
    assert seen["playbook"] == "implement"
    assert out["playbook"] == "implement"


def test_playbook_text_returns_mode_block_for_known_name():
    assert "IMPLEMENT mode" in playbook_text("implement")
    assert "RESEARCH mode" in playbook_text("research")
    # case-insensitive + whitespace tolerant
    assert playbook_text(" Implement ") == playbook_text("implement")


def test_playbook_text_empty_for_unknown_or_none():
    assert playbook_text(None) == ""
    assert playbook_text("") == ""
    assert playbook_text("nonexistent") == ""


def test_playbook_names_lists_the_four_modes():
    assert set(playbook_names()) == {"implement", "research", "review", "design"}
