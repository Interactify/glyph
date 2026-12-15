"""A seam test counts only when it fails without its producer."""
import os

from glyph.improve.integration_scan import scan
from glyph.knowledge.gaps import GapStore
from glyph.tools.captured import run_shell_captured
from glyph.tools.whole_system import run_seams
from glyph.whole.run import whole_system
from glyph.whole.seams import load_seam_tests, run_seam_tests
from glyph.whole.span import change_span
from tests.backend.whole_fixtures import (PY, Commands, api_repo, commit, git, leftover, make_repo,
                                          marker_for, seam_script, seam_yaml, site_main, site_repo,
                                          smoke, snapshot)


def _roots(parts):
    return dict(parts)


async def _seams(tmp_path, parts, *, line=""):
    from glyph.knowledge.project_facts import ProjectFacts
    from glyph.whole.ask import allow_live
    allow_live(ProjectFacts(str(tmp_path / "pdir")), "said in this test")
    return await run_seams("p1", parts, project_dir=str(tmp_path / "pdir"), asker=None, line=line,
                           smoke=smoke, run_command=Commands())


def _two(tmp_path, **site_kw):
    m = marker_for(tmp_path)
    return [("api", api_repo(tmp_path / "api", m)),
            ("site", site_repo(tmp_path / "site", m, **site_kw))]


def test_a_seam_file_with_an_unknown_key_contributes_nothing(tmp_path):
    make_repo(tmp_path / "site", {
        ".glyph/seams/a.yaml": "name: a\nseam: GET /api/jobs\nrun: x\nretries: 3\n",
        ".glyph/seams/b.yaml": "name: b\nseam: GET /api/jobs/:id\nrun: y\ntimeout: 2m\n",
        ".glyph/seams/c.yaml": "name: c\nseam: fetch the jobs\nrun: z\n",
        ".glyph/seams/d.yaml": "seam: event job.done\nrun: z\n",
        ".glyph/seams/e.yaml": "name: e\nseam: table jobs\nrun: z\ntimeout: 90m\n",
        ".glyph/seams/f.yaml": "- not a mapping\n",
    })
    tests, problems = load_seam_tests({"site": str(tmp_path / "site")})
    assert [(t.name, t.seam, t.timeout) for t in tests] == [("b", "GET /api/jobs/{}", 120.0),
                                                             ("e", "table jobs", 600.0)]
    assert len(problems) == 4
    assert any("`retries` is not part of a seam test" in p for p in problems)
    assert any("'fetch the jobs' is not a seam" in p for p in problems)
    assert any("has no `name`" in p for p in problems)
    assert tests[0].root == str(tmp_path / "site")


async def test_a_test_that_crosses_the_seam_passes_up_and_fails_without_its_producer(tmp_path):
    parts = _two(tmp_path)
    res = await _seams(tmp_path, parts)
    assert res["ok"] is True
    [r] = res["results"]
    assert (r["verdict"], r["producer"], r["seen_in_producer_output"]) == ("crosses", "api", True)
    assert res["verdict"] == ("GET /api/jobs: crossed by 'jobs list' (fails without api; the "
                              "request is in api's output).")
    assert leftover(marker_for(tmp_path)) == []


async def test_a_test_that_does_not_need_the_producer_is_not_counted(tmp_path):
    parts = _two(tmp_path, seams=False)
    commit(tmp_path / "site", {".glyph/seams/jobs.yaml":
                               seam_yaml("always green", "GET /api/jobs", "-c 'print(1)'")})
    res = await _seams(tmp_path, parts)
    [r] = res["results"]
    assert r["verdict"] == "not_crossing"
    assert "passes without api, so it proves nothing" in res["verdict"]
    rows = [(g.kind, g.part, g.subject) for g in GapStore(tmp_path / "pdir").open()]
    assert ("seam_test_not_crossing", "api", "GET /api/jobs") in rows


async def test_a_red_seam_test_is_red_not_a_gap(tmp_path):
    m = marker_for(tmp_path)
    parts = [("api", api_repo(tmp_path / "api", m, payload='{"jobs": "wrong"}')),
             ("site", site_repo(tmp_path / "site", m))]
    res = await _seams(tmp_path, parts)
    [r] = res["results"]
    assert r["verdict"] == "red"
    assert "fails with everything up" in res["verdict"]
    assert not [g for g in GapStore(tmp_path / "pdir").open() if g.kind.startswith("seam_")]


async def test_a_changed_seam_without_a_test_names_where_to_write_it(tmp_path):
    parts = _two(tmp_path)
    git(tmp_path / "api", "checkout", "-q", "-b", "feature")
    from tests.backend.whole_fixtures import api_server
    commit(tmp_path / "api", {"server.py": api_server(("/api/jobs", "/api/work"))}, "add work")
    commit(tmp_path / "site", {"main.py": site_main(("/api/jobs", "/api/work"))}, "call work")
    res = await _seams(tmp_path, parts, line="main")
    assert res["span"]["api"]["files"] == ["server.py"]
    assert res["span"]["api"]["line"] == "main"
    [u] = res["untested"]
    assert u["seam"] == "GET /api/work" and u["write_in"] == "site"
    assert u["instruction"].startswith("No test crosses GET /api/work. Write one in site (it "
                                       "consumes it) and declare it in site/.glyph/seams/<name>.yaml "
                                       "with name, seam and run.")
    assert "$GLYPH_PRODUCER_URL" in u["instruction"]                     # I5: the contract, named
    assert u["instruction"].endswith("It counts once it fails with api stopped.")
    assert "GET /api/work: no test crosses it." in res["verdict"]
    rows = [(g.kind, g.subject) for g in GapStore(tmp_path / "pdir").open()]
    assert ("seam_untested", "GET /api/work") in rows
    # the declared test still ran, though its seam did not change in site
    assert [r["verdict"] for r in res["results"]] == ["crosses"]

    # writing the test the instruction names makes it count, and resolves the gap
    commit(tmp_path / "site", {"seam_work.py": seam_script("/api/work"),
                               ".glyph/seams/work.yaml": seam_yaml("work", "GET /api/work",
                                                                   "seam_work.py")})
    res = await _seams(tmp_path, parts, line="main")
    assert res["untested"] == []
    assert [r["verdict"] for r in res["results"]] == ["crosses", "crosses"]
    assert not [g for g in GapStore(tmp_path / "pdir").open() if g.kind == "seam_untested"]


async def test_no_part_producing_the_declared_seam_is_not_measured(tmp_path):
    parts = _two(tmp_path)
    commit(tmp_path / "site", {".glyph/seams/ghost.yaml":
                               seam_yaml("ghost", "GET /api/ghost", "seam_jobs.py")})
    res = await _seams(tmp_path, parts)
    by = {r["seam"]: r for r in res["results"]}
    assert by["GET /api/ghost"]["verdict"] == "not_measured"
    assert "no part is seen producing it" in by["GET /api/ghost"]["reason"]
    rows = [(g.kind, g.subject) for g in GapStore(tmp_path / "pdir").open()]
    assert ("seam_producer_unknown", "GET /api/ghost") in rows


async def test_the_producer_address_is_the_one_it_printed(tmp_path):
    parts = _two(tmp_path, seams=False)
    commit(tmp_path / "site", {
        "show_env.py": "import os, sys\nprint('URL=' + os.environ['GLYPH_PRODUCER_URL'])\n"
                       "import main\nsys.exit(0 if main.load(os.environ['GLYPH_PRODUCER_URL'])[0] == 200 "
                       "else 1)\n",
        ".glyph/seams/env.yaml": seam_yaml("env", "GET /api/jobs", "show_env.py")})
    pdir = str(tmp_path / "pdir")
    async with whole_system("p1", parts, project_dir=pdir, smoke=smoke,
                            run_command=Commands()) as run:
        url = run.urls()["api"]
        printed = [ln for ln in open(os.path.join(run.run_dir, "api_web.log")).read().splitlines()
                   if "listening on" in ln]
        assert url == printed[0].split("listening on ")[1].strip()
        tests, _ = load_seam_tests(_roots(parts))
        [r] = await run_seam_tests(run, tests, scan(_roots(parts)))
    assert r.verdict == "crosses"
    assert f"URL={url}" in r.output          # the up-run was handed exactly what the api printed


async def test_the_producer_is_back_for_the_next_test(tmp_path):
    parts = _two(tmp_path)
    commit(tmp_path / "site", {"seam_jobs2.py": seam_script(),
                               ".glyph/seams/jobs2.yaml": seam_yaml("jobs again", "GET /api/jobs",
                                                                    "seam_jobs2.py")})
    pdir = str(tmp_path / "pdir")
    async with whole_system("p1", parts, project_dir=pdir, smoke=smoke,
                            run_command=Commands()) as run:
        tests, _ = load_seam_tests(_roots(parts))
        results = await run_seam_tests(run, tests, scan(_roots(parts)))
        assert [r.verdict for r in results] == ["crosses", "crosses"]
        # and it is running again afterwards, at the address it printed this time
        assert [r.state for r in run.rows_for("api")] == ["ready"]
        assert run.urls()["api"]
        results = await run_seam_tests(run, tests, scan(_roots(parts)))
        assert [r.verdict for r in results] == ["crosses", "crosses"]
    assert leftover(marker_for(tmp_path)) == []


async def test_change_span_reads_only(tmp_path):
    parts = _two(tmp_path)
    git(tmp_path / "api", "checkout", "-q", "-b", "feature")
    commit(tmp_path / "api", {"extra.py": "x = 1\n"})
    (tmp_path / "site" / "dirty.txt").write_text("uncommitted\n")
    before = {n: snapshot(r) for n, r in parts}
    span = await change_span(parts, line="main", run_command=Commands())
    assert span["api"].files == ["extra.py"] and span["api"].examined
    assert span["site"].files == [] and span["site"].dirty is True
    assert {n: snapshot(r) for n, r in parts} == before
    none = await change_span([("x", str(tmp_path / "nowhere"))], line="", run_command=Commands())
    assert none["x"].examined is False and none["x"].reason


async def test_env_none_is_unchanged_and_env_reaches_the_command(tmp_path, monkeypatch):
    monkeypatch.setenv("GLYPH_SEAM_PROBE", "inherited")
    code, out = await run_shell_captured(f"{PY} -c 'import os; print(os.environ.get(\"GLYPH_SEAM_PROBE\"))'")
    assert (code, out.strip()) == (0, "inherited")
    code, out = await run_shell_captured(
        f"{PY} -c 'import os; print(os.environ[\"GLYPH_SEAM_PROBE\"], os.environ[\"PATH\"] != \"\")'",
        env={"GLYPH_SEAM_PROBE": "given"})
    assert (code, out.strip()) == (0, "given True")


async def test_the_tool_reads_the_projects_line(tmp_path, monkeypatch):
    import glyph.tools.whole_system as ws_mod
    from glyph.tools.whole_system import WholeSystemArgs, WholeSystemTool
    seen = {}

    async def fake_run_seams(project_id, parts, **kw):
        seen.update(project_id=project_id, line=kw["line"])
        return {"ok": True}

    monkeypatch.setattr(ws_mod, "run_seams", fake_run_seams)

    async def line(pid):
        return "beta" if pid == "p1" else ""

    parts = [("api", str(tmp_path)), ("site", str(tmp_path))]
    tool = WholeSystemTool(project=lambda: (parts, "p1"), line=line)
    tool.project_dir = str(tmp_path / "pdir")
    assert await tool.run(WholeSystemArgs(action="seams")) == {"ok": True}
    assert seen == {"project_id": "p1", "line": "beta"}


def test_cli_system_seams_prints_each_result(monkeypatch, capsys):
    import argparse

    import httpx

    from glyph import cli

    def handler(request):
        assert request.url.path == "/api/projects/px/whole/seams"
        return httpx.Response(200, json={
            "ok": True, "verdict": "GET /api/jobs: crossed by 'jobs list' (fails without api).",
            "system": "2 parts: api ready, site ready",
            "results": [{"verdict": "crosses", "seam": "GET /api/jobs", "reason": "fails with api stopped",
                         "test": {"name": "jobs list", "part": "site"}}],
            "untested": [{"instruction": "No test crosses GET /api/work. Write one in site …"}],
            "problems": []})

    monkeypatch.setattr(cli, "server_up", lambda: True)
    monkeypatch.setattr(cli, "_client", lambda: httpx.Client(base_url=cli.BASE,
                                                             transport=httpx.MockTransport(handler)))
    cli.cmd_system(argparse.Namespace(op="seams", project="px"))
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("GET /api/jobs: crossed by")
    assert out[1] == "2 parts: api ready, site ready"
    assert out[2].split()[:3] == ["crosses", "GET", "/api/jobs"]
    assert out[3].startswith("untested      No test crosses GET /api/work")
