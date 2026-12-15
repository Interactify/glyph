"""Every `file:line` an answer cites is checked against the code.

A benchmark run asked a model to investigate a change spanning several repositories and cite
file:line for what it claimed. The answer was full of citations — relative to a part's root, or just
a file name — and nothing checked one of them, so a plausible false claim read exactly like a true
one. These are checked by reading the files: no model is asked.
"""
import tempfile
import unittest.mock
from pathlib import Path

import pytest

from glyph.agent.citations import (Checked, Citation, check_citations, citation_note,
                                   find_citations)


# ---- finding --------------------------------------------------------------------------------------

PARAGRAPH = (
    "The queue is filled in `functions/engine/engine.js:86-89` and processed in engine.js:11-38; "
    "the route lives in `api/routes/render.php:22`. The server listens on http://localhost:8080/x "
    "and https://example.com:8443, the job ran at 12:30, the cache is at redis.local:6379, "
    "and an absolute one: /srv/app/main.py:7. Again `functions/engine/engine.js:86-89`, "
    "and a line with a column src/app.ts:12:5."
)


def test_find_citations_by_shape_and_not_urls_times_or_hosts():
    got = find_citations(PARAGRAPH)
    assert [(c.path, c.start, c.end) for c in got] == [
        ("functions/engine/engine.js", 86, 89),
        ("engine.js", 11, 38),
        ("api/routes/render.php", 22, 22),
        ("/srv/app/main.py", 7, 7),
        ("src/app.ts", 12, 12),
    ]
    assert got[0].raw == "functions/engine/engine.js:86-89"      # as written, without the backticks
    assert got[2].raw == "api/routes/render.php:22"


def test_find_citations_ignores_prose_without_a_path_shape():
    assert find_citations("Ratio 3:2, at 09:15:00, localhost:3000, 127.0.0.1:5432, v1.2:3") == []


def test_find_citations_takes_the_first_of_a_list_and_a_trailing_plus():
    got = find_citations("see (`acme.js:242, 249`) and `lib/x.js:355+`.")
    assert [(c.path, c.start) for c in got] == [("acme.js", 242), ("lib/x.js", 355)]


# ---- checking -------------------------------------------------------------------------------------

def _tree(tmp_path: Path) -> list[tuple[str, str]]:
    """Two parts. `shared.js` exists in both (so its bare name is ambiguous); `deep/unique.py`
    exists only in `api`."""
    api, web = tmp_path / "api", tmp_path / "web"
    (api / "src" / "deep").mkdir(parents=True)
    (web / "lib").mkdir(parents=True)
    (api / "src" / "deep" / "unique.py").write_text("".join(f"l{i}\n" for i in range(1, 11)))  # 10
    (api / "src" / "shared.js").write_text("a\nb\nc\n")
    (web / "lib" / "shared.js").write_text("a\nb\n")
    (web / "lib" / "no_newline.txt").write_text("one\ntwo")                               # 2 lines
    # skipped directories never answer a suffix search
    (web / "node_modules" / "pkg").mkdir(parents=True)
    (web / "node_modules" / "pkg" / "hidden.js").write_text("x\n")
    (web / ".cache").mkdir()
    (web / ".cache" / "hidden2.js").write_text("x\n")
    return [("api", str(api)), ("web", str(web))]


def _c(path, start, end=None):
    return Citation(raw=f"{path}:{start}" + (f"-{end}" if end else ""), path=path, start=start,
                    end=end if end is not None else start)


def _status(checked):
    return [c.status for c in checked]


def test_check_citations_resolves_every_spelling(tmp_path):
    roots = _tree(tmp_path)
    api = roots[0][1]
    cites = [
        _c(f"{api}/src/deep/unique.py", 3),           # absolute
        _c("api/src/deep/unique.py", 10),             # part-prefixed
        _c("src/deep/unique.py", 1),                  # relative to a root
        _c("deep/unique.py", 2, 5),                   # unique path suffix
        _c("unique.py", 4),                           # bare file name, by suffix
        _c("lib/no_newline.txt", 2),                  # last line has no newline
    ]
    checked = check_citations(cites, roots)
    assert _status(checked) == ["ok"] * 6, checked
    assert checked[3].resolved == str(Path(api, "src", "deep", "unique.py").resolve())
    assert checked[3].lines == 10
    assert checked[5].lines == 2


def test_check_citations_says_what_does_not_check_out(tmp_path):
    roots = _tree(tmp_path)
    cites = [
        _c("shared.js", 1),                   # in both parts
        _c("src/missing.js", 1),              # nowhere
        _c("deep/unique.py", 11),             # one past the end
        _c("deep/unique.py", 8, 14),          # a range that runs past the end
        _c("unique.py", 0),                   # there is no line 0
        _c("hidden.js", 1),                   # only inside node_modules
        _c("hidden2.js", 1),                  # only inside a hidden directory
        _c("/etc/passwd", 1),                 # absolute, but outside every part
    ]
    checked = check_citations(cites, roots)
    assert _status(checked) == ["ambiguous", "no_such_file", "line_out_of_range",
                                "line_out_of_range", "line_out_of_range", "no_such_file",
                                "no_such_file", "no_such_file"], checked
    assert checked[2].lines == 10


def test_a_part_prefixed_path_wins_over_an_ambiguous_suffix(tmp_path):
    roots = _tree(tmp_path)
    checked = check_citations([_c("web/lib/shared.js", 2), _c("web/shared.js", 2)], roots)
    assert _status(checked) == ["ok", "ok"]          # the second by suffix inside the named part
    assert checked[0].lines == 2


def test_a_bare_name_the_answer_named_in_full_elsewhere_is_that_file(tmp_path):
    """`shared.js` is in both parts — but an answer that cited `web/lib/shared.js:1` meant that one
    when it later says `shared.js:2`. Its line is then checked against that file."""
    roots = _tree(tmp_path)
    checked = check_citations([_c("shared.js", 2), _c("web/lib/shared.js", 1), _c("shared.js", 3)],
                              roots)
    assert _status(checked) == ["ok", "ok", "line_out_of_range"], checked
    assert checked[0].resolved == checked[1].resolved
    # both candidates named in full: still a guess which one a bare name means
    both = check_citations([_c("api/src/shared.js", 1), _c("web/lib/shared.js", 1),
                            _c("shared.js", 1)], roots)
    assert _status(both) == ["ok", "ok", "ambiguous"]


def test_the_suffix_walk_is_bounded_and_cached_per_call(tmp_path):
    import glyph.agent.citations as cit
    roots = _tree(tmp_path)
    walked = []
    real = cit.os.walk

    def counting(top, *a, **kw):
        walked.append(top)
        return real(top, *a, **kw)
    with unittest.mock.patch.object(cit.os, "walk", counting):
        check_citations([_c("unique.py", 1), _c("shared.js", 1), _c("x/nope.js", 1)], roots)
    assert sorted(walked) == sorted(r for _n, r in roots)     # each root walked once, not per citation

    with unittest.mock.patch.object(cit, "MAX_WALK_FILES", 1):
        got = check_citations([_c("deep/unique.py", 1)], roots)
    assert got[0].status == "no_such_file" and got[0].complete is False


def test_no_roots_checks_nothing_as_found():
    assert _status(check_citations([_c("a/b.js", 1)], [])) == ["no_such_file"]


# ---- the note -------------------------------------------------------------------------------------

def _k(raw, status, lines=None, complete=True):
    path, _, n = raw.rpartition(":")
    first = int(n.split("-")[0])
    return Checked(citation=Citation(raw=raw, path=path, start=first, end=first), status=status,
                   lines=lines, complete=complete)


def test_citation_note_is_quiet_below_three_or_when_all_check_out():
    assert citation_note([]) is None
    assert citation_note([_k("a.js:1", "no_such_file"), _k("b.js:2", "no_such_file")]) is None
    assert citation_note([_k("a.js:1", "ok"), _k("b.js:2", "ok"), _k("c.js:3", "ok")]) is None


def test_citation_note_wording():
    note = citation_note([
        _k("x.js:900", "line_out_of_range", lines=700),
        _k("y.php:12", "no_such_file"),
        _k("z.js:4", "ambiguous"),
        _k("ok.js:1", "ok", lines=10),
    ])
    assert note == ("Checked 4 file references in this answer: 3 could not be confirmed — "
                    "`x.js:900` (the file has 700 lines), `y.php:12` (no such file in this project), "
                    "`z.js:4` (more than one file in this project matches).")


def test_citation_note_lists_at_most_eight():
    note = citation_note([_k(f"f{i}.js:{i + 1}", "no_such_file") for i in range(11)])
    assert note.startswith("Checked 11 file references in this answer: 11 could not be confirmed — ")
    assert "`f7.js:8`" in note and "`f8.js:9`" not in note
    assert note.endswith(", and 3 more.")


def test_citation_note_does_not_claim_absence_after_a_capped_search():
    note = citation_note([_k("a.js:1", "no_such_file", complete=False),
                          _k("b.js:1", "ok"), _k("c.js:1", "ok")])
    assert "no such file" not in note
    assert "not found in the files searched" in note


# ---- through the run's tail -----------------------------------------------------------------------

async def test_a_delivered_answer_gets_its_citations_checked(monkeypatch):
    """The note has to reach the session — emitted AND persisted — not merely be computable."""
    import glyph.agent.engine as engine_mod
    from glyph.agent.engine import Engine
    from glyph.knowledge.store import KnowledgeStore
    from glyph.persistence.db import Database
    from glyph.tools.base import ToolRegistry

    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        roots = _tree(tmp_path)
        answer = ("The job is picked in `src/deep/unique.py:3-4`, sent from `shared.js:1` in "
                  "`web/lib/no_newline.txt:2`, and finished at `deep/unique.py:400`.")

        async def answering(task, llm, registry, store, emit, **kw):
            emit(engine_mod.ev.AssistantMessageComplete(content=answer))
            return [{"role": "user", "content": task}, {"role": "assistant", "content": answer}]

        db = await Database.connect(str(tmp_path / "t.db"))
        try:
            await db.create_project("p1", "P")
            for name, root in roots:
                await db.create_part("p1", name, root)
            await db.create_session("s1", "p1", "S")
            seen: list = []
            with unittest.mock.patch.object(engine_mod, "run_task", answering):
                e = Engine(db=db, llm_factory=lambda m=None: object(),
                           registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                           store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"),
                                                                    str(tmp_path / f"p_{pid}")),
                           broadcast=seen.append, reflect_enabled=lambda: False,
                           verify_enabled=lambda: False)
                e.start()
                await e.enqueue("s1", "p1", "where does the job go?")
                await e.resume(); await e.queue_idle()

            want = ("Checked 4 file references in this answer: 2 could not be confirmed — "
                    "`shared.js:1` (more than one file in this project matches), "
                    "`deep/unique.py:400` (the file has 10 lines).")
            notices = [x.get("message", "") for x in seen if x.get("type") == "notice"]
            assert want in notices, notices
            notes = [m["content"] for m in await db.get_messages("s1") if m["role"] == "note"]
            assert want in notes, notes
            assert (await db.get_session("s1"))["status"] == "done"
        finally:
            await db.close()


async def test_a_project_without_parts_is_not_checked(monkeypatch):
    import glyph.agent.citations as cit
    import glyph.agent.engine as engine_mod
    from glyph.agent.engine import Engine
    from glyph.knowledge.store import KnowledgeStore
    from glyph.persistence.db import Database
    from glyph.tools.base import ToolRegistry

    called = []
    monkeypatch.setattr(cit, "check_citations", lambda *a, **kw: called.append(a) or [])
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        answer = "See `a/b.js:1`, `a/c.js:2` and `a/d.js:3`."

        async def answering(task, llm, registry, store, emit, **kw):
            emit(engine_mod.ev.AssistantMessageComplete(content=answer))
            return [{"role": "user", "content": task}, {"role": "assistant", "content": answer}]

        db = await Database.connect(str(tmp_path / "t.db"))
        try:
            await db.create_project("p1", "P")
            await db.create_session("s1", "p1", "S")
            seen: list = []
            with unittest.mock.patch.object(engine_mod, "run_task", answering):
                e = Engine(db=db, llm_factory=lambda m=None: object(),
                           registry_factory=lambda store=None, disabled=None: ToolRegistry([]),
                           store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"),
                                                                    str(tmp_path / f"p_{pid}")),
                           broadcast=seen.append, reflect_enabled=lambda: False,
                           verify_enabled=lambda: False)
                e.start()
                await e.enqueue("s1", "p1", "q")
                await e.resume(); await e.queue_idle()
            assert called == []
            assert not [x for x in seen if x.get("type") == "notice"
                        and "file references" in x.get("message", "")]
        finally:
            await db.close()


def test_citation_note_says_one_reference_and_names_what_it_checked():
    note = citation_note([_k("a.js:1", "no_such_file")], min_citations=1, what="review")
    assert note.startswith("Checked 1 file reference in this review: 1 could not be confirmed")


def test_a_tilde_meaning_about_is_not_part_of_the_path():
    """A reviewer wrote `~acme.js:190-295` ("about"), and the check reported "no such file" —
    a false alarm against a correct reference. A leading `~` not followed by `/` is not a path."""
    from glyph.agent.citations import find_citations
    got = find_citations("handbrakeConvert ~worker.js:190-295 and ~/src/app.py:3")
    assert [(c.path, c.start, c.end) for c in got] == [("worker.js", 190, 295), ("~/src/app.py", 3, 3)]
