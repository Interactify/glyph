"""A benchmark is a data file: a TOML beside the Markdown doc its scoring sheet comes from."""
import pytest

from glyph.bench.definition import DefinitionError, load

DOC = """# A benchmark

Intro.

## How to run it

```text
the prompt
```

## Scoring sheet

- one point per thing.

## Known false claims

- a claim.

## Results

| Date | Model | Score |
|---|---|---|
| 2026-01-01 | m | 9 |
"""


def _write(tmp_path, sections='["Scoring sheet", "Known false claims"]', extra=""):
    (tmp_path / "b.md").write_text(DOC)
    t = tmp_path / "b.toml"
    t.write_text(f'''id = "b"
title = "A benchmark"
source = "repo"
prompt = """the prompt"""
clarify_answer = "decide yourself"
sheet_file = "b.md"
sheet_sections = {sections}
{extra}''')
    return t


def test_a_definition_loads_with_its_defaults(tmp_path):
    b = load(_write(tmp_path))
    assert (b.id, b.title, b.source, b.prompt, b.clarify_answer) == (
        "b", "A benchmark", "repo", "the prompt", "decide yourself")
    assert (b.n, b.max_minutes, b.think, b.verify) == (3, 45, True, True)
    assert b.sheet_file == (tmp_path / "b.md").resolve()


def test_the_sheet_text_is_the_listed_sections_verbatim(tmp_path):
    text = load(_write(tmp_path)).sheet_text()
    assert text == ("## Scoring sheet\n\n- one point per thing.\n\n"
                    "## Known false claims\n\n- a claim.\n")
    assert "Results" not in text and "2026-01-01" not in text


def test_definition_refuses_the_results_section(tmp_path):
    with pytest.raises(DefinitionError, match="Results"):
        load(_write(tmp_path, sections='["Scoring sheet", "Results"]'))
    with pytest.raises(DefinitionError, match="Results"):
        load(_write(tmp_path, sections='["results"]'))


def test_a_section_the_doc_does_not_have_is_refused(tmp_path):
    with pytest.raises(DefinitionError, match="Nope"):
        load(_write(tmp_path, sections='["Nope"]'))


def test_an_unknown_source_or_a_missing_field_is_refused(tmp_path):
    t = _write(tmp_path)
    t.write_text(t.read_text().replace('source = "repo"', 'source = "somewhere"'))
    with pytest.raises(DefinitionError, match="source"):
        load(t)
    t = _write(tmp_path)
    t.write_text(t.read_text().replace('prompt = """the prompt"""', ""))
    with pytest.raises(DefinitionError, match="prompt"):
        load(t)


def test_overrides_are_read(tmp_path):
    b = load(_write(tmp_path, extra="n = 5\nmax_minutes = 10\nthink = false\nverify = false\n"))
    assert (b.n, b.max_minutes, b.think, b.verify) == (5, 10, False, False)
