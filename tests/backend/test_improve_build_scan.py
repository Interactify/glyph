"""Scanning a project must try to BUILD it and list what the build says.

Until now the improve scan ran lint/audit tools only, so a project that did not compile looked
perfectly healthy on the board — the breakage surfaced indirectly, as every fix getting rejected for
"gate failed: build". A build failure is the single most important thing to know about a repo, so it
becomes a finding of its own, in its own category, at high severity."""
import json

import pytest

import glyph.improve.sources as src
from glyph.improve.scan import scan_project
from glyph.improve.sources import BUILD_CATEGORY, parse_build_failure, run_scanners

_NEXT_OUTPUT = """\
./src/app/blog/page.tsx
26:11  Warning: Using `<img>` could result in slower LCP  @next/next/no-img-element

Failed to compile.

./src/app/blog/[slug]/page.tsx:14:36
Type error: Cannot find module 'unified' or its corresponding type declarations.
"""


def test_parse_build_failure_points_at_the_broken_file(tmp_path):
    (tmp_path / "src" / "app" / "blog" / "[slug]").mkdir(parents=True)
    (tmp_path / "src" / "app" / "blog" / "[slug]" / "page.tsx").write_text("x")
    f = parse_build_failure("npm build", _NEXT_OUTPUT, str(tmp_path))[0]
    assert f.category == BUILD_CATEGORY and f.tool == "build" and f.rule_id == "npm build"
    assert f.file == "src/app/blog/[slug]/page.tsx" and f.line == 14
    assert "Cannot find module 'unified'" in f.message
    assert f.severity == "high"


def test_parse_build_failure_ignores_a_path_that_is_not_in_the_repo(tmp_path):
    """The output is full of path-looking text (stack frames, node_modules, URLs). Only a path that
    actually resolves inside the project is trustworthy enough to pin a finding to."""
    f = parse_build_failure("npm build", _NEXT_OUTPUT, str(tmp_path))[0]
    assert f.file == "" and f.line is None
    assert "Cannot find module 'unified'" in f.message      # still reported, just unlocated


def test_parse_build_failure_falls_back_to_the_last_line(tmp_path):
    f = parse_build_failure("cargo check", "something went sideways\n", str(tmp_path))[0]
    assert f.message == "something went sideways"


def test_a_green_build_produces_no_finding(tmp_path):
    assert parse_build_failure("npm build", "", str(tmp_path)) == []


async def test_run_scanners_builds_when_the_build_category_is_asked_for(tmp_path):
    called = []

    async def probe(wd):
        called.append(wd)
        return parse_build_failure("npm build", "Failed to compile.\nType error: boom", wd)

    async def rc(argv, cwd):
        return ""
    found = await run_scanners(str(tmp_path), {BUILD_CATEGORY}, rc, build_probe=probe)
    assert called == [str(tmp_path)]
    assert [f.category for f in found] == [BUILD_CATEGORY]


async def test_run_scanners_does_not_build_when_the_category_was_not_asked_for(tmp_path):
    called = []

    async def probe(wd):
        called.append(wd)
        return []

    async def rc(argv, cwd):
        return ""
    await run_scanners(str(tmp_path), {"security"}, rc, build_probe=probe)
    assert called == []


async def test_scan_turns_a_build_failure_into_a_proposal(tmp_path, monkeypatch):
    async def probe(wd):
        return parse_build_failure("npm build", "Failed to compile.\nType error: boom", wd)
    monkeypatch.setattr(src, "default_build_probe", probe)

    async def rc(argv, cwd):
        return ""
    res = await scan_project(str(tmp_path), {BUILD_CATEGORY}, rc)
    assert res.shown == 1
    p = res.proposals[0]
    assert p.category == BUILD_CATEGORY and p.tier == "verifiable" and p.est_risk == "high"
    assert "boom" in p.title
    assert "dependencies" not in p.planned_change      # the old fallback wording made no sense here


# --- the gate for a build proposal ---------------------------------------------------------------

_BUILD_PROP = {"id": "b1", "category": BUILD_CATEGORY, "area": "src/app/page.tsx",
               "title": "[npm build] Type error", "rationale": "r", "planned_change": "c",
               "tier": "verifiable",
               "source": {"tool": "build", "rule_id": "npm build", "file": "src/app/page.tsx",
                          "line": 14, "severity": "high",
                          "baseline_build": {"passed": False, "output": "was red"}},
               "est_risk": "high", "status": "in_progress"}


async def _gate(tmp_path, monkeypatch, *, build_passes, changed):
    import glyph.improve.execute as ex
    from glyph.improve.execute import evaluate_fix

    async def suite(wd):
        return {"passed": True, "output": "ok"}

    async def build(wd):
        return {"passed": build_passes, "output": "" if build_passes else "Type error: still broken"}
    monkeypatch.setattr(ex, "_run_test_suite", suite)
    monkeypatch.setattr(ex, "_run_build_suite", build)

    rescans = []

    async def probe(wd):
        rescans.append(wd)          # a second full build would be minutes wasted to learn what
        return []                   # `_run_build_suite` above already measured
    monkeypatch.setattr(src, "default_build_probe", probe)

    async def rc(argv, cwd):
        if argv[:2] == ["git", "diff"]:
            return "".join(c + "\n" for c in changed) if "--name-only" in argv else " x | 1 +\n"
        return ""
    res = await evaluate_fix(str(tmp_path), _BUILD_PROP, run_command=rc, base_ref="base")
    assert rescans == [], "the build must not be run a second time to re-check itself"
    return res


async def test_a_repaired_build_passes_even_though_the_fix_spilled_outside_one_file(tmp_path, monkeypatch):
    """A compile error is fixed by touching the broken file, its imports, a tsconfig, sometimes a
    missing @types dependency. Holding it to one file would reject nearly every real fix — and the
    oracle here is already the strongest one the gate has: the project builds again."""
    res = await _gate(tmp_path, monkeypatch, build_passes=True,
                      changed=["src/app/page.tsx", "package.json", "tsconfig.json"])
    assert res["passed"] is True
    assert res["checks"]["build"] is True               # the build IS the oracle for a build finding
    assert "scoped_diff" not in res["checks"]           # recorded below, not gated
    assert res["scoped_diff"] is False                  # and reported honestly to the reviewer


async def test_a_build_still_broken_is_rejected(tmp_path, monkeypatch):
    res = await _gate(tmp_path, monkeypatch, build_passes=False, changed=["src/app/page.tsx"])
    assert res["passed"] is False and res["checks"]["build"] is False
    # the "already red before this fix" exemption must NOT excuse the very thing being fixed
    assert res.get("build_baseline_red") is not True
