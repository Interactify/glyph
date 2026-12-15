"""A URL the human pasted is the one URL in a research run that provably was NOT invented — and it
was the only one the browse allowlist rejected.

The allowlist exists so a researcher can't cite links it hallucinated: `search` records every result
URL into a shared set and `browser` refuses anything else. But the set was fed by search alone, so a
link in the user's own brief (or in a clarification answer) came back as "this URL did not come from
a search, so it is likely made up" — and the model went off searching for the page it had been handed."""
import pytest

from glyph.agent.research import deep_research, urls_in
from glyph.agent.llm import AssistantTurn
from glyph.knowledge.store import KnowledgeStore


def test_urls_in_finds_a_plain_pasted_link():
    assert urls_in("Ville du kunne vinde det her?\nhttps://www.euroinvestor.dk/nyheder/vind-250000-kr") \
        == {"https://www.euroinvestor.dk/nyheder/vind-250000-kr"}


def test_urls_in_drops_trailing_sentence_punctuation():
    """A link at the end of a sentence, in parentheses, or quoted — the punctuation is the prose's,
    not the URL's, and one stray character makes the allowlist miss."""
    for text, want in [
        ("see https://a.dk/x.", "https://a.dk/x"),
        ("(https://a.dk/x)", "https://a.dk/x"),
        ("[https://a.dk/x]", "https://a.dk/x"),
        ('"https://a.dk/x",', "https://a.dk/x"),
        ("https://a.dk/x!", "https://a.dk/x"),
    ]:
        assert urls_in(text) == {want}, text


def test_urls_in_keeps_meaningful_trailing_characters():
    assert urls_in("https://a.dk/s?q=1&p=2") == {"https://a.dk/s?q=1&p=2"}
    assert urls_in("https://en.wikipedia.org/wiki/Foo_(bar)") == {"https://en.wikipedia.org/wiki/Foo_(bar)"}


def test_urls_in_reads_a_markdown_link():
    assert urls_in("read [the piece](https://a.dk/x) today") == {"https://a.dk/x"}


def test_urls_in_takes_every_link_and_ignores_bare_text():
    assert urls_in("http://a.dk and https://b.dk/y") == {"http://a.dk", "https://b.dk/y"}
    assert urls_in("just talking about euroinvestor.dk") == set()
    assert urls_in("") == set()


def test_the_extracted_string_is_what_the_guard_actually_matches_on():
    """Seeding is only worth anything if `urls_in` and the browser guard agree on the exact string.
    The realistic near-miss is the trailing full stop: the user ends a sentence with the link, and one
    stray character would put the allowlist entry and the URL the model types in different buckets."""
    from glyph.tools.browser import _canon_url
    seeded = urls_in("Ville du kunne vinde det her?\n"
                     "https://www.euroinvestor.dk/nyheder/vind-250000-kr.")
    typed = "https://www.euroinvestor.dk/nyheder/vind-250000-kr"
    assert _canon_url(typed) in {_canon_url(u) for u in seeded}


# --- the wiring: the researcher's browser must start out allowed to open the user's link ----------

class _Browser:
    def __init__(self):
        self.allowed_urls = None


class _Search:
    def __init__(self):
        self.seen_urls = self.cache = self.max_calls = None


class _Registry:
    def __init__(self):
        self.tools = {"browser": _Browser(), "search": _Search()}

    def get(self, name):
        return self.tools.get(name)


class _LLM:
    model = "test"

    def __init__(self, contents):
        self.contents, self.i = list(contents), 0

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        c = self.contents[self.i]; self.i += 1
        return AssistantTurn(content=c, tool_calls=[])


async def _armed_browser(tmp_path, monkeypatch, brief, *, context_block="", asker=None, llm=None):
    """Run deep_research far enough that it arms a sub-registry, and hand back that browser."""
    import glyph.agent.research as r
    reg = _Registry()

    async def fake_run_agent(*a, **k):
        return []                                   # the wiring already happened before this call
    monkeypatch.setattr(r, "run_agent", fake_run_agent)

    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    await deep_research(brief, "hurtig",
                        llm=llm or _LLM(["d1", "## Resumé\nx", ""]),
                        registry_factory=lambda: reg, store=store, emit=lambda e: None,
                        asker=asker, context_block=context_block)
    return reg.tools["browser"]


async def test_the_users_own_link_is_navigable_from_the_start(tmp_path, monkeypatch):
    url = "https://www.euroinvestor.dk/nyheder/vind-250000-kr"
    b = await _armed_browser(tmp_path, monkeypatch, f"Ville du kunne vinde det her?\n{url}")
    assert b.allowed_urls is not None                # the anti-hallucination guard is still armed
    assert url in b.allowed_urls                     # but it no longer blocks the human's own link


async def test_a_link_from_the_project_context_is_navigable_too(tmp_path, monkeypatch):
    b = await _armed_browser(tmp_path, monkeypatch, "research this",
                             context_block="Project site: https://example.dk/docs")
    assert "https://example.dk/docs" in b.allowed_urls


async def test_a_link_the_user_gives_while_clarifying_is_navigable_too(tmp_path, monkeypatch):
    """Clarification answers are the user talking too — a URL there is just as human-supplied."""
    async def asker(q):
        return "start here: https://a.dk/seed"
    llm = _LLM(["scope q?", "", "d1", "## Resumé\nx", ""])
    b = await _armed_browser(tmp_path, monkeypatch, "research this", asker=asker, llm=llm)
    assert "https://a.dk/seed" in b.allowed_urls


async def test_an_invented_link_is_still_refused(tmp_path, monkeypatch):
    b = await _armed_browser(tmp_path, monkeypatch, "research the danish stock market")
    assert b.allowed_urls == set()                   # nothing human-supplied → nothing pre-allowed
