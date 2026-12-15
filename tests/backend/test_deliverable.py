"""The deliverable census — the layer that judges the SUM of a finished plan, where every layer
below only ever judged its own step."""
from types import SimpleNamespace

from glyph.agent.accept_runner import extract_path_check
from glyph.agent.deliverable import Census, deliverable_census, workspace_has_code
from glyph.agent.loop import DOC_EXTS


def _node(acceptance="", result_files=None, status="done", children=None, touched=None):
    return SimpleNamespace(acceptance=acceptance, result_files=result_files or [],
                           status=status, children=children or [], touched=touched or [])


def _census(nodes, work_dir, *, history=None, owned=True):
    """`history`: what the project's repositories changed since the plan started — None when that
    could not be read."""
    return deliverable_census(nodes, str(work_dir), baseline_owned=owned, changed_since_start=history,
                              extract_path_check=extract_path_check, doc_exts=DOC_EXTS)


def test_yesterdays_project_docs_only_greenfield_is_not_done(tmp_path):
    """One markdown file, no code anywhere: the project was described, not built."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "architecture.md").write_text("# plan")
    c = _census([_node(acceptance="docs/architecture.md exists",
                       result_files=["docs/architecture.md"])], tmp_path)
    assert c.ok is False
    assert "described, not built" in c.reason


def test_a_real_build_passes(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.ts").write_text("export {}")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "architecture.md").write_text("# plan")
    c = _census([_node(result_files=["docs/architecture.md"]),
                 _node(result_files=["src/main.ts"])], tmp_path)
    assert c.ok is True and "src/main.ts" in c.produced


def test_a_promised_path_that_does_not_exist_fails(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "other.ts").write_text("x")
    c = _census([_node(acceptance="creates `src/main.ts` with the entry point",
                       result_files=["src/other.ts"])], tmp_path)
    assert c.ok is False and c.missing == ["src/main.ts"]
    assert "promised" in c.reason


def test_only_done_nodes_promises_count(tmp_path):
    # a skipped/blocked task's promise is already reported by the partial-plan notification
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x = 1")
    c = _census([_node(acceptance="creates `src/never.py`", status="blocked"),
                 _node(result_files=["src/a.py"])], tmp_path)
    assert c.ok is True


def test_docs_into_an_existing_codebase_is_a_legitimate_task(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1")           # pre-existing code
    c = _census([_node(result_files=["README.md"])], tmp_path)
    assert c.ok is True                                          # a docs task is real work


def test_nothing_changed_anywhere_since_the_plan_started_fails(tmp_path):
    c = _census([_node()], tmp_path, history=[])
    assert c.ok is False and "no files were produced" in c.reason


def test_nothing_recorded_and_no_readable_history_is_could_not_audit(tmp_path):
    """Nothing to judge "nothing" by — the census must not invent a failure out of missing
    telemetry, whoever owns the repository."""
    c = _census([_node()], tmp_path, history=None)
    assert c.ok is True and "could not audit" in c.reason


def test_a_plan_that_changed_nothing_in_someone_else_s_repository_is_not_judged(tmp_path):
    """The bug was already fixed, the question was answered: in a repository Glyph does not own,
    a plan may rightly change nothing. Only a project Glyph is building fails for it."""
    c = _census([_node()], tmp_path, history=[], owned=False)
    assert c.ok is True and "not judged" in c.reason


def test_bookkeeping_files_do_not_count_as_deliverables(tmp_path):
    c = _census([_node(result_files=[".glyph/blueprints/s1/t.md"])],
                tmp_path, history=[".glyph/blueprints/s1/manifest.json"])
    assert c.ok is False                                        # nothing REAL was produced


def test_a_document_under_docs_atlas_is_a_real_deliverable(tmp_path):
    """`docs/atlas/` was Glyph's generated output and counted as bookkeeping. Nothing generates it
    any more, so it is the person's own docs directory — a plan that delivers a document there has
    delivered something, and must not read as finished-without-its-deliverable."""
    (tmp_path / "docs" / "atlas").mkdir(parents=True)
    (tmp_path / "docs" / "atlas" / "_project.md").write_text("# the map\n")
    (tmp_path / "app.py").write_text("x = 1\n")        # a built workspace, so only the path is judged
    c = _census([_node(result_files=["docs/atlas/_project.md"])],
                tmp_path, history=["docs/atlas/_project.md"])
    assert c.ok is True, c.reason
    assert "docs/atlas/_project.md" in c.produced


def test_workspace_has_code_ignores_docs_json_and_dot_dirs(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config.py").write_text("x")           # inside .git → ignored
    (tmp_path / "notes.md").write_text("#")
    (tmp_path / "package.json").write_text("{}")
    assert workspace_has_code(str(tmp_path)) is False
    (tmp_path / "app.py").write_text("x = 1")
    assert workspace_has_code(str(tmp_path)) is True


def test_census_serialises_for_the_notification():
    c = Census(ok=False, reason="r", produced=["a"], missing=["b"])
    assert c.to_dict() == {"ok": False, "reason": "r", "produced": ["a"], "missing": ["b"]}


# --- the app is not always the workspace ------------------------------------------------------------
# The Global Front plan worked in llmtest/cc, the game lived in cc/global-front/, and the acceptance
# said "core/rng.js" and "package.json". The census looked only at the root and turned a finished,
# verified plan into "blocked — the plan finished without its deliverable".

def _global_front(tmp_path):
    app = tmp_path / "global-front"
    (app / "src" / "core").mkdir(parents=True)
    (app / "package.json").write_text("{}")
    for f in ("rng.js", "engine.js"):
        (app / "src" / "core" / f).write_text("export {}")
    return tmp_path


def test_promised_files_one_folder_down_are_found(tmp_path):
    ws = _global_front(tmp_path)
    c = _census([_node(acceptance="A core/rng.js exports a seeded PRNG",
                       result_files=["global-front/src/core/rng.js"]),
                 _node(acceptance="package.json lists three + vite",
                       result_files=["global-front/package.json"])], ws)
    assert c.ok is True, c.missing


def test_a_promise_that_exists_nowhere_below_still_fails(tmp_path):
    ws = _global_front(tmp_path)
    c = _census([_node(acceptance="core/camera.js exposes the rig",
                       result_files=["global-front/src/core/engine.js"])], ws)
    assert c.ok is False and c.missing == ["core/camera.js"]


def test_a_match_is_on_whole_path_segments(tmp_path):
    (tmp_path / "mycore").mkdir()
    (tmp_path / "mycore" / "rng.js").write_text("x")
    c = _census([_node(acceptance="core/rng.js exports a PRNG", result_files=["mycore/rng.js"])], tmp_path)
    assert c.ok is False and c.missing == ["core/rng.js"]


def test_dependencies_do_not_satisfy_a_promise(tmp_path):
    (tmp_path / "node_modules" / "x" / "core").mkdir(parents=True)
    (tmp_path / "node_modules" / "x" / "core" / "rng.js").write_text("x")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.js").write_text("x")
    c = _census([_node(acceptance="core/rng.js exports a PRNG", result_files=["src/main.js"])], tmp_path)
    assert c.ok is False


def test_glyphs_own_task_files_are_not_listed_as_produced(tmp_path):
    ws = _global_front(tmp_path)
    c = _census([_node(result_files=[".glyph/blueprints/s/manifest.json", "global-front/package.json"])], ws)
    assert c.produced == ["global-front/package.json"]


# --- "nothing produced" is judged from what every repository shows ---------------------------------
# Measured (session 8a388912, "Milestone 4"): each of ten sub-agents committed its own work itself —
# clock.js, economy.js, ai.js, battle.js, campaign.js — and the commit Glyph made after each task
# held only the task tree. `result_files` is read off Glyph's commit alone, so all ten were [], and
# the census blocked the finished milestone with "no files were produced at all" while the code was
# on disk and in the history. `result_files` is empty the same way in every repository Glyph does not
# commit to.

def _milestone_four(tmp_path):
    core = tmp_path / "global-front" / "src" / "core"
    core.mkdir(parents=True)
    (core / "clock.js").write_text("export class Clock {}")
    return tmp_path


def test_what_a_task_recorded_it_touched_is_produced(tmp_path):
    ws = _milestone_four(tmp_path)
    c = _census([_node(acceptance="src/core/clock.js (was a 1-line stub) exposes a real clock",
                       touched=["global-front/src/core/clock.js"])], ws)
    assert c.ok is True, c.reason
    assert c.produced == ["global-front/src/core/clock.js"]


def test_work_in_another_repository_of_the_project_is_produced(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1")
    c = _census([_node(touched=["../web/src/api.js"])], tmp_path, history=[])
    assert c.ok is True and c.produced == ["../web/src/api.js"]


def test_commits_since_the_plan_started_are_produced(tmp_path):
    """A tree from before tasks recorded what they touched: the history is what is left to read."""
    ws = _milestone_four(tmp_path)
    c = _census([_node(acceptance="src/core/clock.js (was a 1-line stub) exposes a real clock")], ws,
                history=["global-front/src/core/clock.js"])
    assert c.ok is True, c.reason
    assert "global-front/src/core/clock.js" in c.produced


def test_bookkeeping_is_left_out_of_the_history_too(tmp_path):
    ws = _milestone_four(tmp_path)
    c = _census([_node()], ws, history=[".glyph/blueprints/s/m4-01.md", "global-front/src/core/clock.js"])
    assert c.produced == ["global-front/src/core/clock.js"]


def test_a_promise_is_still_missing_whatever_else_changed(tmp_path):
    """A real missing deliverable: plenty was written, but not the file a task promised."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "other.ts").write_text("x")
    c = _census([_node(acceptance="creates `src/main.ts` with the entry point",
                       touched=["src/other.ts"])], tmp_path, history=["src/other.ts"])
    assert c.ok is False and c.missing == ["src/main.ts"]


def test_a_docs_only_plan_is_described_not_built_whichever_evidence_shows_it(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "architecture.md").write_text("# plan")
    for c in (_census([_node(touched=["docs/architecture.md"])], tmp_path, history=None),
              _census([_node()], tmp_path, history=["docs/architecture.md"])):
        assert c.ok is False and "described, not built" in c.reason


# --- prose is not a promised path ---------------------------------------------------------------------
# Measured (session b2ee5bda, "Milestone 3"): "regions.js/alliances.js render modules present" was
# read as one file that exists nowhere, and a finished milestone was blocked for it.

def test_two_file_names_joined_by_a_slash_are_not_a_missing_file(tmp_path):
    worldmap = tmp_path / "global-front" / "src" / "layers" / "worldmap"
    worldmap.mkdir(parents=True)
    for f in ("regions.js", "alliances.js"):
        (worldmap / f).write_text("export {}")
    (tmp_path / "global-front" / "src" / "sim").mkdir()
    (tmp_path / "global-front" / "src" / "sim" / "world.js").write_text("export {}")
    c = _census([_node(acceptance="npm run verify:all passes with new Layer 1 checks: validate:regions, "
                                  "build:regions geometry, regions.js/alliances.js render modules "
                                  "present + no Math.random, world.js state API",
                       touched=["global-front/src/layers/worldmap/regions.js"])], tmp_path)
    assert c.ok is True, c.missing
