import json, pytest
from pathlib import Path
from glyph.improve.scan import scan_project

@pytest.mark.asyncio
async def test_scan_maps_findings_to_proposals(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[tool.ruff]\n")
    (tmp_path / "pkg").mkdir(); (tmp_path / "pkg" / "a.py").write_text("import os\n")
    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            return json.dumps([{"code": "F401", "message": "`os` imported but unused",
                                "filename": str(tmp_path / "pkg" / "a.py"),
                                "location": {"row": 1, "column": 1}}])
        raise FileNotFoundError(argv[0])
    result = await scan_project(str(tmp_path), {"bugfix"}, fake_run)
    assert result.shown == 1 and result.total == 1
    p = result.proposals[0]
    assert p.category == "bugfix" and p.tier == "verifiable"
    assert p.area == "pkg/a.py"                    # area is always the file path
    assert "F401" in p.title and p.source["rule_id"] == "F401"
    assert p.id and p.status == "proposed"

@pytest.mark.asyncio
async def test_scan_dedupes_identical_findings(tmp_path):
    (tmp_path / "pyproject.toml").write_text("")
    async def fake_run(argv, cwd):
        row = {"code": "F401", "message": "m", "filename": str(tmp_path / "a.py"),
               "location": {"row": 1, "column": 1}}
        if argv[0] == "ruff":
            return json.dumps([row, row])          # same finding twice
        raise FileNotFoundError(argv[0])
    result = await scan_project(str(tmp_path), {"bugfix"}, fake_run)
    assert result.shown == 1


@pytest.mark.asyncio
async def test_scan_caps_per_category_and_reports_drop(tmp_path):
    (tmp_path / "pyproject.toml").write_text("")
    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            rows = [{"code": f"F{i:03d}", "message": "m", "filename": str(tmp_path / f"a{i}.py"),
                     "location": {"row": 1, "column": 1}} for i in range(60)]  # 60 distinct low-sev nits
            return json.dumps(rows)
        raise FileNotFoundError(argv[0])
    result = await scan_project(str(tmp_path), {"bugfix"}, fake_run, cap=25)
    assert result.total == 60                        # all distinct findings counted
    assert result.shown == 25                        # but the board is capped
    assert result.dropped_cap == 35


@pytest.mark.asyncio
async def test_scan_severity_floor_drops_low(tmp_path):
    (tmp_path / "pyproject.toml").write_text("")
    async def fake_run(argv, cwd):
        if argv[0] == "bandit":
            return json.dumps({"results": [
                {"test_id": "B101", "issue_text": "assert", "filename": str(tmp_path / "a.py"),
                 "line_number": 1, "issue_severity": "LOW"},
                {"test_id": "B602", "issue_text": "shell", "filename": str(tmp_path / "b.py"),
                 "line_number": 2, "issue_severity": "HIGH"}]})
        raise FileNotFoundError(argv[0])
    result = await scan_project(str(tmp_path), {"security"}, fake_run, min_severity="med")
    assert result.total == 2 and result.shown == 1 and result.dropped_severity == 1
    assert result.proposals[0].source["rule_id"] == "B602"   # the HIGH one survives


async def test_two_parts_with_the_same_finding_are_two_proposals(tmp_path):
    """A proposal's id is sha1(tool|rule_id|file|line) and its dedup key is the same four fields —
    both relative to the scanned directory. Two repositories of one solution routinely hold the
    same relative path: `package.json` with the same advisory is the ordinary case, not a contrived
    one. Without the part in both keys, one repository's finding silently replaces the other's and
    the user is told about half of what was found.

    A single-repository project keeps byte-identical ids, so a dismissal made before this still
    sticks."""
    from glyph.improve.scan import _proposal_id
    from glyph.knowledge.improve import Proposal, ProposalStore

    class F:
        tool, rule_id, file, line = "npm-audit", "GHSA-x", "package.json", 0

    assert _proposal_id(F(), "") == _proposal_id(F())            # unchanged with no part
    assert _proposal_id(F(), "site") != _proposal_id(F(), "render")

    def prop(part):
        return Proposal(id=_proposal_id(F(), part), category="dependencies", area="a",
                        title="t", rationale="r", planned_change="c", tier="verifiable",
                        source={"tool": "npm-audit", "rule_id": "GHSA-x", "file": "package.json",
                                "line": 0},
                        est_risk="low", part=part)

    store = ProposalStore(str(tmp_path))
    kept = store.replace_for_categories({"dependencies"}, [prop("site"), prop("render")])
    assert len(kept) == 2, "the same advisory in two repositories is two findings, not one"
    assert {p.part for p in kept} == {"site", "render"}


async def test_a_scan_covers_every_part_of_the_solution(tmp_path):
    """The Improve scan read the project's single root, so on a four-repo solution it examined one
    repository and reported the result as the project's. Combined with the project root drifting to
    whichever repo was touched last, the user scanned the marketing site and saw its npm advisories
    presented as the whole project's findings.

    Each part is scanned in its own directory and its findings carry its name, which is what lets
    Fix, Merge and PR act in the right repository. The per-category cap applies PER PART, so a noisy
    repository cannot bury a quiet one's findings — and the dropped counts still add up across the
    solution so a capped scan is not silent."""
    from glyph.improve.scan import scan_solution

    seen = []

    async def run_command(argv, cwd):
        seen.append(cwd)
        if argv[:1] == ["npm"]:
            return json.dumps({"vulnerabilities": {
                "left-pad": {"severity": "high", "via": [{"title": "bad", "url": "u"}],
                             "range": "<1", "nodes": ["node_modules/left-pad"]}}})
        return ""

    for name in ("api", "site"):
        d = tmp_path / name
        d.mkdir()
        (d / "package.json").write_text("{}")
        (d / "package-lock.json").write_text("{}")

    res = await scan_solution([("api", str(tmp_path / "api")), ("site", str(tmp_path / "site"))],
                              {"dependencies"}, run_command)
    assert {str(tmp_path / "api"), str(tmp_path / "site")} <= set(seen), "both parts were scanned"
    assert {p.part for p in res.proposals} == {"api", "site"}
    # The same advisory in both repositories survives as two, not one.
    assert len({p.id for p in res.proposals}) == len(res.proposals)
    assert res.total >= 2


# --- sweep markers: scan_project/scan_solution filtering findings already declared dealt with ----
# Markers (and so `changed_files`) are keyed by (part, category) — a project is often several
# repositories and a commit sha only ever means something in ONE of them. `part == ""` is the
# single-repository case scan_project defaults to when the caller doesn't pass one.

def _two_ruff_findings(tmp_path):
    async def fake_run(argv, cwd):
        if argv[0] == "ruff":
            rows = [{"code": "F401", "message": "m", "filename": str(tmp_path / "a.py"),
                     "location": {"row": 1, "column": 1}},
                    {"code": "F401", "message": "m", "filename": str(tmp_path / "b.py"),
                     "location": {"row": 1, "column": 1}}]
            return json.dumps(rows)
        raise FileNotFoundError(argv[0])
    return fake_run


@pytest.mark.asyncio
async def test_scan_with_no_changed_files_arg_reports_everything_exactly_as_today(tmp_path):
    """The regression that would be invisible: a project with no markers must behave EXACTLY as
    before this feature existed — no `changed_files` kwarg passed at all."""
    (tmp_path / "pyproject.toml").write_text("")
    result = await scan_project(str(tmp_path), {"bugfix"}, _two_ruff_findings(tmp_path))
    assert result.total == 2 and result.shown == 2
    assert result.dropped_swept == 0


@pytest.mark.asyncio
async def test_scan_suppresses_findings_in_files_unchanged_since_the_marker(tmp_path):
    (tmp_path / "pyproject.toml").write_text("")
    changed_files = {("", "bugfix"): {"b.py"}}          # only b.py changed since the marker
    result = await scan_project(str(tmp_path), {"bugfix"}, _two_ruff_findings(tmp_path),
                                changed_files=changed_files)
    assert result.total == 2
    assert result.shown == 1
    assert result.dropped_swept == 1
    assert result.proposals[0].source["file"] == "b.py"


@pytest.mark.asyncio
async def test_scan_reports_findings_in_files_changed_since_the_marker(tmp_path):
    (tmp_path / "pyproject.toml").write_text("")
    changed_files = {("", "bugfix"): {"a.py", "b.py"}}  # both touched since the marker
    result = await scan_project(str(tmp_path), {"bugfix"}, _two_ruff_findings(tmp_path),
                                changed_files=changed_files)
    assert result.total == 2 and result.shown == 2 and result.dropped_swept == 0


@pytest.mark.asyncio
async def test_scan_never_suppresses_dependencies_even_with_a_changed_files_entry(tmp_path):
    (tmp_path / "package.json").write_text("{}")
    (tmp_path / "package-lock.json").write_text("{}")
    async def fake_run(argv, cwd):
        if argv[:1] == ["npm"]:
            return json.dumps({"vulnerabilities": {
                "left-pad": {"severity": "high", "via": [{"title": "bad", "url": "u"}],
                             "range": "<1", "nodes": ["node_modules/left-pad"]}}})
        return ""
    # A marker under "dependencies" must be inert — dependencies is a STREAM, not a stock pile.
    changed_files = {("", "dependencies"): set()}
    result = await scan_project(str(tmp_path), {"dependencies"}, fake_run, changed_files=changed_files)
    assert result.shown == 1 and result.dropped_swept == 0


@pytest.mark.asyncio
async def test_scan_reports_everything_when_the_marker_commit_no_longer_resolves(tmp_path):
    """The caller (server.py) is expected to OMIT a (part, category) pair when its marker's commit
    no longer exists — this pins that an omitted pair degrades to reporting everything rather than
    a bad ref crashing the scan or, worse, being silently swept."""
    (tmp_path / "pyproject.toml").write_text("")
    result = await scan_project(str(tmp_path), {"bugfix"}, _two_ruff_findings(tmp_path),
                                changed_files={})     # marker existed but resolved to nothing
    assert result.total == 2 and result.shown == 2 and result.dropped_swept == 0


@pytest.mark.asyncio
async def test_scan_solution_scopes_suppression_to_the_matching_part(tmp_path):
    """Each part is its own repository with its own history — a marker's commit that resolves in one
    part's repo has no bearing on another's, so a (part, category) pair only ever suppresses THAT
    part, even though the SAME changed_files dict is handed to every part's scan_project call."""
    from glyph.improve.scan import scan_solution
    for name in ("api", "site"):
        d = tmp_path / name
        d.mkdir()
        (d / "pyproject.toml").write_text("")

    async def run_command(argv, cwd):
        if argv[0] == "ruff":
            # `filename` inside `cwd` (the part's OWN root), not outside it — a finding whose file
            # can't be made relative to the scanned root falls back to an absolute path (sources.py's
            # `_rel`), which `is_swept` never suppresses (see sweeps.py) regardless of `changed_files`,
            # so an out-of-root path here would defeat the very part-scoping this test is about.
            return json.dumps([{"code": "F401", "message": "m", "filename": str(Path(cwd) / "a.py"),
                                "location": {"row": 1, "column": 1}}])
        return ""

    # Only "api" has an entry (its marker resolved there); "site" has none at all, so a stale/foreign
    # commit there must not suppress anything even though it's the identical relative path.
    changed_files = {("api", "bugfix"): set()}    # a.py unchanged in api → suppressed
    res = await scan_solution([("api", str(tmp_path / "api")), ("site", str(tmp_path / "site"))],
                              {"bugfix"}, run_command, changed_files=changed_files)
    by_part = {p.part: p for p in res.proposals}
    assert "api" not in by_part                 # suppressed in api
    assert "site" in by_part                     # reported in site (no marker there)
    assert res.dropped_swept == 1


@pytest.mark.asyncio
async def test_scan_solution_a_marker_in_one_part_never_suppresses_another(tmp_path):
    """Two parts, the SAME category, two DIFFERENT commits — sweeping one part must not silently
    sweep the other's identically-named file too. This is the exact bug a part-less marker had."""
    from glyph.improve.scan import scan_solution
    for name in ("api", "site"):
        d = tmp_path / name
        d.mkdir()
        (d / "pyproject.toml").write_text("")

    async def run_command(argv, cwd):
        if argv[0] == "ruff":
            return json.dumps([{"code": "F401", "message": "m", "filename": str(Path(cwd) / "a.py"),
                                "location": {"row": 1, "column": 1}}])
        return ""

    changed_files = {("api", "bugfix"): set()}    # api swept; site carries no marker of its own
    res = await scan_solution([("api", str(tmp_path / "api")), ("site", str(tmp_path / "site"))],
                              {"bugfix"}, run_command, changed_files=changed_files)
    by_part = {p.part for p in res.proposals}
    assert by_part == {"site"}
