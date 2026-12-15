"""The large tier keeps the prompt a server caches close to append-only: in-run compaction trims deep so it fires
rarely (each firing rewrites results early in the prompt, and everything after them is read again). It no longer
shows every tool from the first turn: measured slower and costlier than a small core (expose_core)."""

from glyph.agent.engine import TOP_LEVEL_CORE, expose_core
from glyph.agent.loop import _compact_run_messages, _estimate_tokens
from glyph.tools.base import ToolRegistry

from tests.backend.test_tools_on_demand import _Stub


def _reg():
    return ToolRegistry([_Stub("files"), _Stub("shell"), _Stub("browser", "Control a real web browser"),
                         _Stub("recall", "Fetch a trimmed result")])


def test_the_core_is_kept_small():
    reg = expose_core(_reg(), TOP_LEVEL_CORE)
    assert reg.get("find_tool") is not None and {t.name for t in reg.hidden()} >= {"browser", "recall"}


def _run(n: int) -> list[dict]:
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "task"}]
    for i in range(n):
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": "r" * 4000})
    return msgs


def test_deep_compaction_trims_to_well_below_where_it_engaged():
    limit = 10_000
    shallow, deep = _run(40), _run(40)
    assert _compact_run_messages(shallow, limit, keep_recent=2)
    assert _compact_run_messages(deep, limit, keep_recent=2, depth=0.35)
    assert _estimate_tokens(shallow) >= 0.65 * limit
    assert _estimate_tokens(deep) < 0.41 * limit
