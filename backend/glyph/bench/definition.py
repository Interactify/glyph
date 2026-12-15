"""A benchmark is a data file: a TOML that names its prompt, how a clarifying question is answered,
and which sections of its Markdown doc make the scoring sheet.

    id = "…"                     title = "…"
    source = "project" | "repo"  # a run needs --project <id|name>, or --repo <path>
    prompt = \"\"\"…\"\"\"           # verbatim
    clarify_answer = "…"
    n = 3   max_minutes = 45   think = true   verify = true
    sheet_file = "doc.md"        # relative to the TOML
    sheet_sections = ["…"]       # `## ` headings of sheet_file, copied verbatim into the sheet

A doc's `## Results` names models and scores, so it must never reach a blind scorer: a definition
that lists it is refused.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

SOURCES = ("project", "repo")
#: The one section that may never reach a sheet.
FORBIDDEN_SECTION = "results"


class DefinitionError(ValueError):
    """A benchmark file that cannot be run as written."""


@dataclass(frozen=True)
class Benchmark:
    id: str
    title: str
    source: str
    prompt: str
    clarify_answer: str
    n: int = 3
    max_minutes: float = 45
    think: bool = True
    verify: bool = True
    sheet_file: Path | None = None
    sheet_sections: tuple[str, ...] = ()
    path: Path | None = field(default=None, compare=False)
    #: The effort the task runs at ("" = the scratch's own default).
    effort: str = ""
    #: Run in the work root before the question is asked; a non-zero exit skips the run.
    setup: str = ""
    #: Run in the work root after the scratch is stopped, on every path (scores and cleans up).
    after: str = ""

    def sheet_text(self) -> str:
        """The listed sections of `sheet_file`, verbatim, in the order listed."""
        if self.sheet_file is None:
            return ""
        return "\n".join(section(self.sheet_file.read_text(), name) for name in self.sheet_sections)


def section(doc: str, name: str) -> str:
    """The `## name` section of a Markdown doc — its heading line through the line before the next
    `## ` (or `# `) heading, verbatim, with trailing blank lines dropped and one newline kept.
    Raises KeyError when the doc has no such heading."""
    lines = doc.splitlines(keepends=True)
    start = next((i for i, ln in enumerate(lines) if ln.rstrip("\r\n") == f"## {name}"), None)
    if start is None:
        raise KeyError(name)
    end = len(lines)
    in_fence = False
    for i in range(start + 1, len(lines)):
        if lines[i].lstrip().startswith("```"):
            in_fence = not in_fence
        if not in_fence and (lines[i].startswith("## ") or lines[i].startswith("# ")):
            end = i
            break
    return "".join(lines[start:end]).rstrip() + "\n"


def _is_results(name: str) -> bool:
    return name.strip().lower() == FORBIDDEN_SECTION


def load(path: str | Path) -> Benchmark:
    path = Path(path).resolve()
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise DefinitionError(f"{path}: {exc}") from None

    def need(key: str, kind=str):
        if key not in data:
            raise DefinitionError(f"{path.name}: `{key}` is required")
        value = data[key]
        if not isinstance(value, kind) or (kind is str and not value.strip()):
            raise DefinitionError(f"{path.name}: `{key}` must be a non-empty {kind.__name__}")
        return value

    source = need("source")
    if source not in SOURCES:
        raise DefinitionError(f"{path.name}: `source` must be one of {', '.join(SOURCES)}, "
                              f"not {source!r}")
    sections = tuple(data.get("sheet_sections") or ())
    if not all(isinstance(s, str) for s in sections):
        raise DefinitionError(f"{path.name}: `sheet_sections` must be a list of headings")
    for s in sections:
        if _is_results(s):
            raise DefinitionError(f"{path.name}: `sheet_sections` lists `{s}` — the Results name "
                                  "models and scores and must never reach a blind scorer")
    sheet_file = None
    if data.get("sheet_file"):
        sheet_file = (path.parent / str(data["sheet_file"])).resolve()
        if not sheet_file.is_file():
            raise DefinitionError(f"{path.name}: no sheet file at {sheet_file}")
        doc = sheet_file.read_text()
        for s in sections:
            try:
                section(doc, s)
            except KeyError:
                raise DefinitionError(f"{path.name}: {sheet_file.name} has no section "
                                      f"`## {s}`") from None
    elif sections:
        raise DefinitionError(f"{path.name}: `sheet_sections` needs a `sheet_file`")

    def number(key, default, kind):
        value = data.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise DefinitionError(f"{path.name}: `{key}` must be a positive number")
        return kind(value)

    def flag(key, default):
        value = data.get(key, default)
        if not isinstance(value, bool):
            raise DefinitionError(f"{path.name}: `{key}` must be true or false")
        return value

    def text(key):
        value = data.get(key, "")
        if not isinstance(value, str):
            raise DefinitionError(f"{path.name}: `{key}` must be a string")
        return value.strip()

    from glyph.agent.effort import normalize_effort
    effort = text("effort")
    if effort and not normalize_effort(effort):
        raise DefinitionError(f"{path.name}: `effort` {effort!r} is not an effort level")

    return Benchmark(id=need("id"), title=need("title"), source=source, prompt=need("prompt"),
                     clarify_answer=need("clarify_answer"), n=number("n", 3, int),
                     max_minutes=number("max_minutes", 45, float), think=flag("think", True),
                     verify=flag("verify", True), sheet_file=sheet_file, sheet_sections=sections,
                     path=path, effort=normalize_effort(effort) if effort else "",
                     setup=text("setup"), after=text("after"))
