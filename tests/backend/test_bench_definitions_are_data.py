"""The benchmarks are data, and the runner names no project.

Every name this test guards against is DERIVED from the benchmark files themselves — their sheet
files, their titles, the repositories their "How to run it" examples point at — so this file names
no project either, and a third benchmark is guarded the moment it is added.
"""
import re
import tomllib
from pathlib import Path

import pytest

from glyph.bench.definition import load, section

ROOT = Path(__file__).resolve().parents[2]
BENCH_DIR = ROOT / "docs" / "benchmarks"
RUNNER = sorted((ROOT / "backend" / "glyph" / "bench").glob("*.py"))
TOMLS = sorted(BENCH_DIR.glob("*.toml"))
#: Words too generic to name anything: English words shorter than five letters, and these.
GENERIC = {"benchmark", "render", "split", "website", "claims"}


def _text_block(doc: str) -> str:
    """The first ```text block of a doc, without its fences or the newline before the closing one."""
    m = re.search(r"^```text\n(.*?)\n```$", doc, flags=re.S | re.M)
    assert m, "the doc has a ```text block"
    return m.group(1)


def _how_to_run(doc: str) -> str:
    return section(doc, "How to run it")


def test_there_are_two_benchmarks_of_different_sources():
    assert len(TOMLS) >= 2
    assert {load(t).source for t in TOMLS} == {"project", "repo"}


@pytest.mark.parametrize("toml", TOMLS, ids=lambda p: p.stem)
def test_each_toml_prompt_is_byte_identical_to_its_docs_text_block(toml):
    bench = load(toml)
    assert bench.prompt.encode() == _text_block(bench.sheet_file.read_text()).encode()


@pytest.mark.parametrize("toml", TOMLS, ids=lambda p: p.stem)
def test_every_listed_sheet_section_exists_and_results_is_not_listed(toml):
    bench = load(toml)                           # load() itself refuses both
    doc = bench.sheet_file.read_text()
    assert bench.sheet_sections
    for name in bench.sheet_sections:
        assert f"\n## {name}\n" in doc
        assert name.strip().lower() != "results"
    assert "## Results" in doc, "the doc keeps its Results — they just never reach a sheet"
    assert "| Date | Model |" not in bench.sheet_text()


def _tokens(text: str) -> set[str]:
    return {w.lower() for w in re.split(r"[^A-Za-z0-9]+", text)
            if len(w) >= 5 and w.lower() not in GENERIC}


def _project_names() -> set[str]:
    names: set[str] = set()
    for toml in TOMLS:
        bench = load(toml)
        names |= _tokens(bench.sheet_file.stem)
        names |= _tokens(bench.title)
        how = _how_to_run(bench.sheet_file.read_text())
        # the repositories the examples point at: --repo/--project values, and anything under llmtest/
        for m in re.finditer(r"--(?:repo|project)[ =](\S+)", how):
            if not m.group(1).startswith("<"):
                names |= _tokens(Path(m.group(1).rstrip("/")).name)
        for m in re.finditer(r"llmtest/([A-Za-z0-9._-]+)", how):
            names |= _tokens(m.group(1))
    return names


def _named(text: str, names: set[str]) -> list[str]:
    return sorted(n for n in names if n in text.lower())


def test_the_runner_names_no_project():
    names = _project_names()
    assert names, "the data names at least one project to guard against"
    assert RUNNER
    for py in RUNNER:
        assert not _named(py.read_text(), names), f"{py.name} names {_named(py.read_text(), names)}"


#: Frameworks and engines a benchmark project might be built on. The plan forbids naming a
#: framework in the runner as well; these cannot be derived from the data (a website benchmark
#: names none by design), so they are listed. Matched as whole words.
FRAMEWORKS = ("laravel", "django", "rails", "nextjs", "next.js", "react", "vue", "svelte",
              "angular", "wordpress", "drupal", "symfony", "express", "nuxt", "gatsby", "flask",
              "godot", "unreal", "unity", "handbrake", "aerender", "ffmpeg")


def _frameworks_named(text: str) -> list[str]:
    return sorted(f for f in FRAMEWORKS
                  if re.search(rf"(?<![a-z0-9]){re.escape(f)}(?![a-z0-9])", text.lower()))


def test_the_runner_names_no_framework():
    for py in RUNNER:
        assert not _frameworks_named(py.read_text()), f"{py.name} names {_frameworks_named(py.read_text())}"
    assert _frameworks_named("if (root / 'artisan').exists():  # Laravel") == ["laravel"]
    assert _frameworks_named("the community's opportunity") == []


def test_the_guard_would_catch_a_named_project():
    """Not vacuous: every derived name, written into runner code in any case, is caught."""
    names = _project_names()
    for name in names:
        assert _named(f"if part.name == {name.title()!r}:  # special case", names) == [name]


def test_the_website_benchmark_names_no_repository():
    toml = BENCH_DIR / "website-claims.toml"
    data = tomllib.loads(toml.read_text())
    assert not ({"project", "repo", "repository", "root_dir"} & set(data))
    doc = (BENCH_DIR / "website-claims.md").read_text()
    for m in re.finditer(r"--(?:repo|project)[ =](\S+)", doc):
        assert m.group(1) in ("<repo>", "<copy>"), m.group(0)
    allowed = ("<", "docs/benchmarks/", "backend/.venv/", "~/.glyph/glyph.db")
    for m in re.finditer(r"(?<![\w<>/])(?:~|\.{0,2}/|[A-Za-z0-9_.-]+/)[A-Za-z0-9_./<>-]*", doc):
        path = m.group(0)
        if "/" not in path or path.startswith(allowed) or path in ("/", "./", "llmtest/"):
            continue
        assert path.startswith(allowed), f"the website benchmark names a path: {path}"
