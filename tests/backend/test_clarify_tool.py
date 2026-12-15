from glyph.builtin.tools import ClarifyTool, ClarifyArgs


async def test_clarify_returns_user_answer():
    tool = ClarifyTool()

    async def asker(question: str, options=None, multi: bool = False) -> str:
        assert "size" in question
        return "large"

    tool.asker = asker
    out = await tool.run(ClarifyArgs(question="what size?"))
    assert out["ok"] is True and out["answer"] == "large"


async def test_clarify_without_asker_is_graceful():
    out = await ClarifyTool().run(ClarifyArgs(question="anything?"))
    assert out["ok"] is False
