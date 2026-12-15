"""Durable memory takes a share of the model's budget, not a fixed 1,400 characters.

Measured 2026-10-22 on the Acme project: MEMORY.md held 19 facts (6,950 characters) and every
run said "Used: 3 remembered facts". The cap was sized for an 8k window, and the newest-first order
left out the rules the person had given: never send to customer systems under test, SSO is not to be
changed without approval, the production database is never touched. All 19 are under 1% of a 300k
budget."""
from glyph.agent.context import add_project_context
from glyph.agent.manifest import Manifest
from glyph.knowledge.store import MAX_CONTEXT_CHARS, KnowledgeStore, memory_chars

RULE = "Under tests NEVER send to external customer systems (PromoMats, Oticon, TV2)"


def _store(tmp_path, n=19, size=360):
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    path = tmp_path / "p" / "MEMORY.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    facts = [RULE] + [f"fact {i}: " + "detail " * (size // 7) for i in range(1, n)]
    path.write_text("".join(f"- {f}\n" for f in facts), encoding="utf-8")
    return store


def test_memory_chars_scales_with_the_budget_and_never_drops_below_today():
    assert memory_chars(0) == MAX_CONTEXT_CHARS
    assert memory_chars(8_192) == MAX_CONTEXT_CHARS
    assert memory_chars(38_400) == 3_072            # 2% of a small window is still small
    assert memory_chars(300_000) == 24_000          # 2% of the budget, at ~4 chars a token


def test_a_large_budget_carries_every_fact(tmp_path):
    store = _store(tmp_path)
    kept, total = store.context_facts(max_chars=memory_chars(300_000))
    assert total == 19 and len(kept) == 19 and RULE in kept


def test_a_small_window_keeps_todays_cap(tmp_path):
    store = _store(tmp_path)
    kept, _ = store.context_facts()
    assert sum(len(f) + 2 for f in kept) <= MAX_CONTEXT_CHARS and len(kept) < 19


def test_the_run_prompt_carries_the_rule_under_a_large_budget(tmp_path):
    store = _store(tmp_path)
    m = Manifest()
    add_project_context(m, store, "", budget=300_000)
    assert RULE in m.render()
    small = Manifest()
    add_project_context(small, store, "", budget=8_192)
    assert "fact 1: " not in small.render(), "a small window still gets only the floor"
