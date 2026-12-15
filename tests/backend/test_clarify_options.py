from glyph.builtin.tools import ClarifyTool, ClarifyArgs
from glyph.agent.events import ClarifyRequested


def test_clarify_requested_has_options_default_empty():
    e = ClarifyRequested(id="c1", question="Hvilken type?")
    assert e.options == [] and e.multi is False


async def test_clarify_tool_forwards_options_and_multi_to_asker():
    tool = ClarifyTool()
    captured = {}
    async def asker(question, options=None, multi=False):
        captured["q"] = question
        captured["options"] = options
        captured["multi"] = multi
        return "Website, API"
    tool.asker = asker
    res = await tool.run(ClarifyArgs(question="Which features?", options=["Website", "CLI", "API"], multi=True))
    assert res["ok"] is True and res["answer"] == "Website, API"
    assert captured["options"] == ["Website", "CLI", "API"]
    assert captured["multi"] is True


async def test_clarify_tool_no_options_still_works():
    tool = ClarifyTool()
    async def asker(question, options=None, multi=False): return "svar"
    tool.asker = asker
    res = await tool.run(ClarifyArgs(question="Hvad hedder firmaet?"))
    assert res["answer"] == "svar"
