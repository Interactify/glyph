"""The shared database schema — probably the most fragile seam in a multi-repo system, because a
migration in one repository can rename a column another repository writes, with no route changed and
nothing red anywhere. Producers come from Laravel migrations and Eloquent $fillable; consumers from
query-builder and raw-SQL writes in the other parts."""
from __future__ import annotations

import re
from pathlib import Path

from glyph.knowledge.integrations import MAX_FILE_BYTES, Site, Skip, is_skipped, is_test_path, note_skip

_SCHEMA_BLOCK_RE = re.compile(
    r"""Schema::(?:create|table)\s*\(\s*['"](?P<table>\w+)['"]""")
_COLUMN_RE = re.compile(
    r"""\$table->(?!id\b|timestamps\b|foreign\b)\w+\s*\(\s*['"](?P<col>\w+)['"]""")
_RENAME_RE = re.compile(
    r"""\$table->renameColumn\s*\(\s*['"](?P<old>\w+)['"]\s*,\s*['"](?P<new>\w+)['"]""")
#: Both the single-column and Laravel's array form: dropColumn('a') and dropColumn(['a', 'b']).
_DROP_RE = re.compile(
    r"""\$table->dropColumn\s*\(\s*(?:\[(?P<cols>[^\]]*)\]|['"](?P<col>\w+)['"])""")
_FUNC_DECL_RE = re.compile(r"""\bfunction\s+(?P<name>\w+)\s*\(""")

#: Eloquent model: protected $fillable = ['status', 'percent']; table from $table or class name.
_FILLABLE_RE = re.compile(r"""\$fillable\s*=\s*\[(?P<body>[^\]]*)\]""", re.S)
_MODEL_TABLE_RE = re.compile(r"""\$table\s*=\s*['"](?P<table>\w+)['"]""")
_CLASS_NAME_RE = re.compile(r"""\bclass\s+(?P<name>\w+)""")
_QUOTED_ITEM_RE = re.compile(r"""['"](?P<item>\w+)['"]""")

#: knex('jobs')… .update({ a, b }) / .insert({ … })
_KNEX_TABLE_RE = re.compile(r"""(?:knex|db)\s*\(\s*['"](?P<table>\w+)['"]\s*\)""")
_MUTATION_START_RE = re.compile(r"""\.(?:update|insert)\s*\(\s*\{""")
#: One object-literal key, ANCHORED at the start of its fragment: `ident`, `ident:` or `'ident':`.
#: A searching, unanchored pattern read a column name out of anything: `...patch` yielded jobs.patch,
#: `[key]: v` yielded jobs.v (the key is computed, so its name is not in this file at all), and
#: `...rest` yielded jobs.rest. Each of those became an orphan-consumer edge and an advisory
#: proposal pointing at a column that never existed. A spread or a computed key is not a column
#: name, so nothing is emitted for it.
_KEY_RE = re.compile(
    r"""^(?:(?P<key>[A-Za-z_]\w*)|['"](?P<qkey>[A-Za-z_]\w*)['"])\s*(?::|$)""")

#: Raw-SQL writes: INSERT INTO jobs (status, percent) VALUES (...) / UPDATE jobs SET status = ? ...
_SQL_INSERT_RE = re.compile(
    r"""INSERT\s+INTO\s+[`"']?(?P<table>\w+)[`"']?\s*\(\s*(?P<cols>[^)]*)\)""", re.I)
_SQL_UPDATE_RE = re.compile(
    r"""UPDATE\s+[`"']?(?P<table>\w+)[`"']?\s+SET\s+(?P<body>.+?)(?:\bWHERE\b|;|$)""", re.I)
_SQL_COL_RE = re.compile(r"""^[`"']?(?P<col>[A-Za-z_]\w*)[`"']?$""")
_SQL_ASSIGN_RE = re.compile(r"""^[`"']?(?P<col>[A-Za-z_]\w*)[`"']?\s*=""")


def _files(root: Path, exts: set[str], part: str = "", skipped: list[Skip] | None = None,
           rel_root: Path | None = None, build_dirs: list[str] | None = None):
    """`rel_root` is what a reported path is relative to — the PART root — which is not always the
    directory being walked (migrations are walked from database/migrations/)."""
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix not in exts:
            continue
        rel = path.relative_to(rel_root or root)
        if is_skipped(rel, build_dirs) or is_test_path(rel):
            continue
        try:
            size = path.stat().st_size
            if size > MAX_FILE_BYTES:
                note_skip(skipped, part, rel, "size",
                          f"{size} bytes is over the {MAX_FILE_BYTES}-byte read limit")
                continue
            yield path, path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue


def _rel(path: Path, root: Path) -> str:
    return str(path.relative_to(root)).replace("\\", "/")


def _code_braces(line: str, quote: str | None, in_comment: bool = False
                  ) -> tuple[list[str], str | None, bool]:
    """The { and } characters on this line that are CODE, with the quote and block-comment state
    carried in and out.

    The two other scanners in this file (_extract_mutation_body, _split_top_level) are quote-aware;
    this one originally was not, so a brace inside a string literal — `$table->string('a{b')`, a
    message containing '}' — desynced the function-name stack and flipped later lines between up()
    and down(). Making it quote-aware fixed that, but it was still not comment-aware: a `//` or `#`
    line comment, or a `/* */` block comment, can contain an apostrophe (an English contraction is
    the common case — "Laravel's rename migration"), and that apostrophe was read as opening a
    string that never closes. The frozen quote state then swallows every later brace as string
    content, the function-name stack never pops, and the rest of the file reads as still inside
    up() — replaying down() as if it were up(). That is the exact fabrication this scanner exists to
    prevent, so comment text must be skipped the same way string bodies are: a `//` inside a string
    is not a comment, and a quote inside a comment is not a string, so comment-detection only runs
    when not already inside a quote, and quote-detection only runs when not already inside a
    comment. Both quote state and block-comment state are threaded across lines, because a PHP
    quoted string or a `/* */` comment may span them, and resetting either per line would desync
    just as badly as not tracking it at all."""
    out: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_comment:
            if ch == "*" and line[i + 1:i + 2] == "/":
                in_comment = False
                i += 2
            else:
                i += 1
            continue
        if quote:
            if ch == quote and (i == 0 or line[i - 1] != "\\"):
                quote = None
            i += 1
            continue
        if ch == "/" and line[i + 1:i + 2] == "/":
            break  # `//` line comment: nothing after it on this line is code
        if ch == "#":
            break  # `#` line comment: same
        if ch == "/" and line[i + 1:i + 2] == "*":
            in_comment = True
            i += 2
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch in "{}":
            out.append(ch)
        i += 1
    return out, quote, in_comment


def _active_lines(text: str):
    """Yield (line_no, line) for every line that is either outside any function body, or inside
    `up()`. A standard Laravel migration reverses its rename/drop in `down()`; replaying that
    unconditionally would report a column that no longer exists — the extractor would be pointing
    consumers at a column that isn't there. Anonymous closures (the `function (Blueprint $table) {
    ... }` passed to Schema::table/create) inherit whichever named function they sit inside, since
    that's where the real migration statements live; a bare script with no class/function wrapper at
    all stays at the "outside any function" level throughout, so it is unaffected by this filter."""
    depth = 0
    name_stack: list[str | None] = [None]
    pending_name: str | None = None
    quote: str | None = None
    in_comment = False
    for n, line in enumerate(text.splitlines(), start=1):
        active = name_stack[-1]
        if active is None or active == "up":
            yield n, line
        m = _FUNC_DECL_RE.search(line)
        if m:
            pending_name = m.group("name")
        braces, quote, in_comment = _code_braces(line, quote, in_comment)
        for ch in braces:
            if ch == "{":
                depth += 1
                name_stack.append(pending_name if pending_name is not None else name_stack[-1])
                pending_name = None
            elif ch == "}":
                if depth > 0:
                    depth -= 1
                if len(name_stack) > 1:
                    name_stack.pop()


def _snake(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()


def _pluralize(word: str) -> str:
    if re.search(r"(s|x|z|ch|sh)$", word):
        return word + "es"
    if re.search(r"[^aeiouAEIOU]y$", word):
        return word[:-1] + "ies"
    return word + "s"


def _model_table(text: str) -> str | None:
    """The table an Eloquent model's $fillable belongs to: an explicit $table wins, otherwise the
    class name by Laravel's convention (Job -> jobs). None if neither is present — the caller must
    stay silent rather than guess."""
    m = _MODEL_TABLE_RE.search(text)
    if m:
        return m.group("table")
    m = _CLASS_NAME_RE.search(text)
    if m:
        return _pluralize(_snake(m.group("name")))
    return None


def _producers(part: str, root: Path, skipped: list[Skip] | None = None,
               build_dirs: list[str] | None = None) -> list[Site]:
    """Migrations are applied in filename order, exactly as Laravel applies them, so a later rename
    or drop replaces what an earlier one created. Reporting the pre-rename name would point every
    consumer at a column that no longer exists. Scanning is scoped to database/migrations/ so a
    seeder or factory with a stray Schema:: call doesn't get interleaved into that same authoritative
    timeline; Eloquent $fillable is read separately, from every other .php file."""
    columns: dict[str, tuple[str, int]] = {}          # "table.col" -> (file, line)
    migrations_dir = root / "database" / "migrations"
    migration_files = (
        sorted(_files(migrations_dir, {".php"}, part, skipped, root, build_dirs),
               key=lambda t: t[0].name)
        if migrations_dir.is_dir() else []
    )
    for path, text in migration_files:
        table = ""
        for n, line in _active_lines(text):
            block = _SCHEMA_BLOCK_RE.search(line)
            if block:
                table = block.group("table")
                continue
            if not table:
                continue
            ren = _RENAME_RE.search(line)
            if ren:
                columns.pop(f"{table}.{ren.group('old')}", None)
                columns[f"{table}.{ren.group('new')}"] = (_rel(path, root), n)
                continue
            drop = _DROP_RE.search(line)
            if drop:
                names = (re.findall(r"""['"](\w+)['"]""", drop.group("cols"))
                         if drop.group("cols") is not None else [drop.group("col")])
                for name in names:
                    columns.pop(f"{table}.{name}", None)
                continue
            col = _COLUMN_RE.search(line)
            if col:
                columns[f"{table}.{col.group('col')}"] = (_rel(path, root), n)

    for path, text in _files(root, {".php"}, part, skipped, build_dirs=build_dirs):
        if migrations_dir.is_dir():
            try:
                path.relative_to(migrations_dir)
                continue  # already scanned above, as authoritative migration evidence
            except ValueError:
                pass
        fm = _FILLABLE_RE.search(text)
        if not fm:
            continue
        table = _model_table(text)
        if not table:
            continue  # can't tell which table this model belongs to — silence over a guess
        line_no = text[:fm.start()].count("\n") + 1
        for item in _QUOTED_ITEM_RE.findall(fm.group("body")):
            columns.setdefault(f"{table}.{item}", (_rel(path, root), line_no))

    # Migrations and $fillable are both read by regex, so parsed=False — the argument omitted it
    # and let the field default to True, which is the one thing it must not claim.
    return [Site(part=part, role="produces", kind="table", canonical=key, file=f, line=ln,
                 parsed=False)
            for key, (f, ln) in sorted(columns.items())]


def _extract_mutation_body(line: str, start: int) -> str | None:
    """`start` is the index right after the '{' matched by _MUTATION_START_RE. Walks forward tracking
    brace depth and quote state so a nested object doesn't truncate the capture at its own closing
    brace. Returns None for a literal that isn't balanced on this line — silence over a truncated
    guess."""
    depth = 1
    quote: str | None = None
    i = start
    while i < len(line):
        ch = line[i]
        if quote:
            if ch == quote and line[i - 1] != "\\":
                quote = None
        elif ch in ("'", '"', "`"):
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return line[start:i]
        i += 1
    return None


def _split_top_level(s: str) -> list[str]:
    """Split on commas that sit outside any quoted string and outside any nested bracket/brace/paren
    — used for both the knex mutation body and a raw-SQL column/assignment list, so a comma inside a
    quoted value or a nested object is never mistaken for a field separator."""
    parts: list[str] = []
    depth = 0
    quote: str | None = None
    buf: list[str] = []
    for i, ch in enumerate(s):
        if quote:
            buf.append(ch)
            if ch == quote and s[i - 1] != "\\":
                quote = None
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            buf.append(ch)
            continue
        if ch in "{[(":
            depth += 1
            buf.append(ch)
            continue
        if ch in "}])":
            depth = max(0, depth - 1)
            buf.append(ch)
            continue
        if ch == "," and depth == 0:
            parts.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    if buf:
        parts.append("".join(buf))
    return parts


def _consumers(part: str, root: Path, skipped: list[Skip] | None = None,
               build_dirs: list[str] | None = None) -> list[Site]:
    out: list[Site] = []
    for path, text in _files(root, {".js", ".ts", ".mjs", ".cjs"}, part, skipped,
                              build_dirs=build_dirs):
        for n, line in enumerate(text.splitlines(), start=1):
            table_m = _KNEX_TABLE_RE.search(line)
            start_m = _MUTATION_START_RE.search(line) if table_m else None
            if table_m and start_m:
                body = _extract_mutation_body(line, start_m.end())
                if body is not None:
                    for raw in _split_top_level(body):
                        key = _KEY_RE.match(raw.strip())
                        if key:
                            name = key.group("key") or key.group("qkey")
                            out.append(Site(part=part, role="consumes", kind="table",
                                            canonical=f"{table_m.group('table')}.{name}",
                                            file=_rel(path, root), line=n, parsed=False))
            ins = _SQL_INSERT_RE.search(line)
            if ins:
                for raw in _split_top_level(ins.group("cols")):
                    colm = _SQL_COL_RE.match(raw.strip())
                    if colm:
                        out.append(Site(part=part, role="consumes", kind="table",
                                        canonical=f"{ins.group('table')}.{colm.group('col')}",
                                        file=_rel(path, root), line=n, parsed=False))
            upd = _SQL_UPDATE_RE.search(line)
            if upd:
                for raw in _split_top_level(upd.group("body")):
                    colm = _SQL_ASSIGN_RE.match(raw.strip())
                    if colm:
                        out.append(Site(part=part, role="consumes", kind="table",
                                        canonical=f"{upd.group('table')}.{colm.group('col')}",
                                        file=_rel(path, root), line=n, parsed=False))
    return out


def extract(part: str, root: str | Path, *, skipped: list[Skip] | None = None,
            build_dirs: list[str] | None = None) -> list[Site]:
    root = Path(root)
    return (_producers(part, root, skipped, build_dirs)
            + _consumers(part, root, skipped, build_dirs))
