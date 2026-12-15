"""Unit tests for the project-level multi-repo part resolution now living in server.py
(`_resolve_project_parts` / `_project_path` / `_split_project_path`) — this logic used to sit behind
`AtlasStore` in `knowledge/atlas_project.py` (deleted with the rest of the Codebase Atlas), but was
never itself atlas-specific: resolving a project's raw part rows into repositories, and addressing
paths project-level as `<part>/<path>`, has nothing to do with a generated code map.

Recovered from `git show 1f5a7d8a:tests/backend/test_atlas_project.py` (the pre-deletion commit) and
adapted to the surviving functions — everything that didn't need `AtlasStore` to exercise (i.e.
everything except `union_nodes`/`part_status`/`refresh_parts`/`union_area_summaries`/`missing_parts`/
`composed_headline`, which were genuinely atlas-content composition and went with the rest of it). The
single-part rule silently changes every project-level path if it breaks."""
from glyph.server import _project_path, _resolve_project_parts, _split_project_path


# ---- _resolve_project_parts --------------------------------------------------

def test_resolve_parts_single_part_gets_no_prefix(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n")
    parts = _resolve_project_parts([("api", str(tmp_path))])
    assert len(parts) == 1
    assert parts[0].name == ""                     # today's single-repo behavior: no prefix
    assert parts[0].root_dir == str(tmp_path)


def test_resolve_parts_multi_part_keeps_names(tmp_path):
    a = tmp_path / "a"; a.mkdir()
    b = tmp_path / "b"; b.mkdir()
    parts = _resolve_project_parts([("api", str(a)), ("web", str(b))])
    assert [p.name for p in parts] == ["api", "web"]


def test_resolve_parts_filters_partless_rows(tmp_path):
    a = tmp_path / "a"; a.mkdir()
    parts = _resolve_project_parts([("api", str(a)), ("ghost", "")])
    assert len(parts) == 1 and parts[0].name == ""   # only one usable root → single-part rule


def test_resolve_parts_falls_back_when_no_parts_registered(tmp_path):
    parts = _resolve_project_parts([], fallback_root=str(tmp_path))
    assert len(parts) == 1 and parts[0].name == "" and parts[0].root_dir == str(tmp_path)


def test_resolve_parts_empty_when_nothing_at_all():
    assert _resolve_project_parts([]) == []
    assert _resolve_project_parts(None) == []


# ---- _project_path (project-level path addressing) ----------------------------

def test_project_path_unprefixed_for_single_part():
    assert _project_path("", "pkg/a.py") == "pkg/a.py"
    assert _project_path("", "") == ""


def test_project_path_prefixes_for_named_part():
    assert _project_path("api", "pkg/a.py") == "api/pkg/a.py"
    assert _project_path("api", "") == "api"          # the part's own root


# ---- _split_project_path --------------------------------------------------------

def test_split_project_path_round_trips(tmp_path):
    a = tmp_path / "a"; a.mkdir()
    b = tmp_path / "b"; b.mkdir()
    parts = _resolve_project_parts([("api", str(a)), ("web", str(b))])
    part, rest = _split_project_path("api/pkg/a.py", parts)
    assert part.name == "api" and rest == "pkg/a.py"
    part, rest = _split_project_path("web", parts)
    assert part.name == "web" and rest == ""


def test_split_project_path_unknown_part_returns_none(tmp_path):
    a = tmp_path / "a"; a.mkdir()
    parts = _resolve_project_parts([("api", str(a)), ("web", str(a))])
    part, _rest = _split_project_path("nope/x.py", parts)
    assert part is None


def test_split_project_path_single_part_is_unchanged(tmp_path):
    parts = _resolve_project_parts([], fallback_root=str(tmp_path))
    part, rest = _split_project_path("pkg/a.py", parts)
    assert part is parts[0] and rest == "pkg/a.py"
