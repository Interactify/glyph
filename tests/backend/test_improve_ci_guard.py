"""The CI guard: a fix may not introduce GitHub Actions. Verification here is LOCAL."""
import subprocess

import pytest

from glyph.improve.ci_guard import added_since, added_workflows, guard_message, is_workflow
from glyph.improve.execute import evaluate_fix
import glyph.improve.execute as ex


@pytest.mark.parametrize("path", [
    ".github/workflows/ci.yml",
    ".github/workflows/test.yaml",
    ".github/workflows/nested/release.yml",
    ".GitHub/Workflows/ci.yml",              # a case-insensitive checkout lands in the real directory
])
def test_recognises_a_workflow(path):
    assert is_workflow(path) is True


@pytest.mark.parametrize("path", [
    ".github/ISSUE_TEMPLATE/bug.md",         # blast radius: the rest of .github is not CI
    ".github/CODEOWNERS",
    ".github/dependabot.yml",                # config GitHub reads, but not a pipeline that judges
    ".github/actions/setup/action.yml",      # a composite action is a building block, not a run
    "src/workflows/import.ts",               # the app's own domain word
    "docs/workflows/example.yml",            # a `workflows` dir anywhere else in the tree
    "node_modules/some-pkg/.github/workflows/ci.yml",   # someone else's, vendored
    ".github/workflows/README.md",           # GitHub runs no markdown; nothing was introduced
    ".github/workflows",                     # the directory itself, not a file in it
    "",
])
def test_leaves_everything_else_alone(path):
    assert is_workflow(path) is False


def test_an_added_workflow_is_the_violation_and_an_edited_one_is_not():
    diff = ("A\t.github/workflows/ci.yml\n"
            "M\t.github/workflows/deploy.yml\n"
            "D\t.github/workflows/stale.yml\n"
            "M\tsrc/app.ts\n")
    assert added_workflows(diff) == [".github/workflows/ci.yml"]


def test_moving_a_file_into_the_workflows_directory_introduces_ci():
    # `git mv .github/ci.yml .github/workflows/ci.yml` starts a pipeline exactly as an add does, and
    # only the DESTINATION path says so.
    diff = "R100\t.github/ci.yml\t.github/workflows/ci.yml\n"
    assert added_workflows(diff) == [".github/workflows/ci.yml"]


def test_renaming_one_workflow_to_another_is_not_introducing_ci():
    diff = ("R100\t.github/workflows/ci.yml\t.github/workflows/build.yml\n"
            "C100\t.github/workflows/build.yml\t.github/workflows/build-2.yml\n")
    assert added_workflows(diff) == []


def test_non_name_status_input_yields_nothing_rather_than_nonsense():
    # handed `--stat` text by mistake, the guard must stay silent instead of inventing findings
    assert added_workflows(" .github/workflows/ci.yml | 30 ++++\n 1 file changed\n") == []
    assert added_workflows("") == []


@pytest.mark.asyncio
async def test_added_since_survives_a_git_failure(tmp_path):
    async def run_command(argv, cwd):
        raise RuntimeError("not a git repository")

    assert await added_since(str(tmp_path), "HEAD~1", run_command) == []


def test_the_message_says_why_a_pipeline_is_not_verification_here():
    msg = guard_message([".github/workflows/ci.yml"])
    assert ".github/workflows/ci.yml" in msg
    assert "local" in msg
    assert "as green with it as without it" in msg      # why the suite could not catch this
    assert "belongs to" in msg                          # the honest exit: stop and say so


#: `improvement` so the SCOPE check is advisory (see evaluate_fix) — otherwise a rejection could be
#: the scope rule firing on `.github/…` rather than this guard, and the test would prove nothing.
_PROP = {"id": "c1", "category": "improvement", "area": "tests",
         "title": "Replace 30 version-assert audit tests with a real audit gate",
         "rationale": "the version-assert tests prove nothing", "planned_change": "write a real gate",
         "tier": "subjective", "source": {"area": "tests"}, "est_risk": "med",
         "status": "in_progress"}


def _git(name_status: str, others: str = ""):
    """A run_command that reports `name_status` as the diff, its paths for --name-only, and
    `others` as the untracked files git would list."""
    names = "\n".join(ln.split("\t")[-1] for ln in name_status.splitlines() if "\t" in ln)

    async def run_command(argv, cwd):
        if argv[:3] == ["git", "diff", "--name-status"]:
            return name_status
        if argv[:2] == ["git", "diff"] and "--name-only" in argv:
            return names + "\n"
        if argv[:2] == ["git", "ls-files"]:
            return others
        return ""
    return run_command


@pytest.fixture
def green(monkeypatch):
    async def ok(wd):
        return {"passed": True, "output": "ok", "ran": 1}
    monkeypatch.setattr(ex, "_run_test_suite", ok)
    monkeypatch.setattr(ex, "_run_build_suite", ok)


@pytest.mark.asyncio
async def test_gate_rejects_a_fix_that_adds_a_github_workflow(tmp_path, green):
    run_command = _git("A\t.github/workflows/ci.yml\nM\ttests/AuditTest.php\n")

    res = await evaluate_fix(str(tmp_path), _PROP, run_command=run_command, base_ref="HEAD~1")

    # the suite is green, the build is green, the diff is small — and it is STILL rejected
    assert res["passed"] is False
    assert res["checks"]["verification_stays_local"] is False
    assert "verification_stays_local" in res["reason"]
    assert ".github/workflows/ci.yml" in res["failures"]["verification_stays_local"]


@pytest.mark.asyncio
async def test_the_retry_is_told_why_and_not_merely_that_it_failed(tmp_path, green):
    # `gate_feedback` builds the self-repair prompt out of `failures`. A check that gates without
    # putting its reasoning there tells the next attempt only "gate failed: verification_stays_local",
    # and it writes the same workflow file again — the scope check's own history.
    run_command = _git("A\t.github/workflows/ci.yml\n")

    res = await evaluate_fix(str(tmp_path), _PROP, run_command=run_command, base_ref="HEAD~1")
    feedback = ex.gate_feedback(res)

    assert ".github/workflows/ci.yml" in feedback
    assert "Verification in this project is local" in feedback


@pytest.mark.asyncio
async def test_gate_lets_a_fix_edit_a_workflow_the_repository_already_had(tmp_path, green):
    run_command = _git("M\t.github/workflows/deploy.yml\nM\ttests/AuditTest.php\n")

    res = await evaluate_fix(str(tmp_path), _PROP, run_command=run_command, base_ref="HEAD~1")

    assert "verification_stays_local" not in res["checks"]
    assert res["passed"] is True


@pytest.mark.asyncio
async def test_gate_ignores_the_rest_of_the_github_directory(tmp_path, green):
    run_command = _git("A\t.github/ISSUE_TEMPLATE/bug.md\nA\t.github/CODEOWNERS\n"
                       "A\tsrc/workflows/import.ts\n")

    res = await evaluate_fix(str(tmp_path), _PROP, run_command=run_command, base_ref="HEAD~1")

    assert "verification_stays_local" not in res["checks"]
    assert res["passed"] is True


# --- the workflow the fix never staged -------------------------------------------------------
# Everything above feeds `added_workflows` a synthetic name-status string. These use a REAL
# repository, because the defect is in what git actually reports for a file nothing staged, and no
# hand-written diff can show that.

def _repo(tmp_path):
    """A real git repository with one base commit. Returns (path, base_sha, git)."""
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*argv):
        return subprocess.run(["git", "-c", "user.email=t@t.t", "-c", "user.name=t", *argv],
                              cwd=repo, check=True, capture_output=True, text=True).stdout

    git("init", "-q")
    (repo / "app.py").write_text("print(1)\n")
    git("add", "app.py")
    git("commit", "-q", "--no-verify", "-m", "base")
    return repo, git("rev-parse", "HEAD").strip(), git


async def _real_run(argv, cwd):
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True).stdout


def _write_workflow(repo, name="ci.yml"):
    (repo / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
    (repo / ".github" / "workflows" / name).write_text("name: ci\non: [push]\njobs: {}\n")


@pytest.mark.asyncio
async def test_a_workflow_the_fix_never_staged_is_still_introducing_ci(tmp_path):
    # `git add src/ tests/ && git commit` — the ordinary way a session commits its own work — leaves
    # a workflow it also wrote UNSTAGED. finalize then commits it onto the fix branch with
    # `git add -A` AFTER this gate has passed the fix, and nothing re-checks.
    repo, base, git = _repo(tmp_path)
    _write_workflow(repo)
    (repo / "app.py").write_text("print(2)\n")
    git("add", "app.py")
    git("commit", "-q", "--no-verify", "-m", "fix: the thing")

    # the premise, measured rather than assumed: no diff against any ref mentions the file
    assert ".github" not in git("diff", "--name-status", base, "--")

    assert await added_since(str(repo), base, _real_run) == [".github/workflows/ci.yml"]


@pytest.mark.asyncio
async def test_it_still_reaches_the_branch_which_is_why_that_matters(tmp_path):
    # The consequence spelled out: finalize's own sweep, run verbatim, puts the unstaged workflow on
    # the fix branch that becomes the PR.
    repo, base, git = _repo(tmp_path)
    _write_workflow(repo)
    (repo / "app.py").write_text("print(2)\n")
    git("add", "app.py")
    git("commit", "-q", "--no-verify", "-m", "fix: the thing")

    git("add", "-A")
    git("commit", "-q", "--no-verify", "-m", "autopilot: capture leftover working changes")

    assert "A\t.github/workflows/ci.yml" in git("diff", "--name-status", base, "--")


@pytest.mark.asyncio
async def test_a_workflow_git_will_never_commit_is_not_a_finding(tmp_path):
    # `.gitignore` excludes it, so finalize's `git add -A` will not commit it either: it cannot
    # reach the branch, and rejecting a fix over it would be the guard inventing a violation.
    repo, base, git = _repo(tmp_path)
    (repo / ".gitignore").write_text(".github/\n")
    git("add", ".gitignore")
    git("commit", "-q", "--no-verify", "-m", "ignore")
    base = git("rev-parse", "HEAD").strip()
    _write_workflow(repo)
    (repo / "app.py").write_text("print(2)\n")
    git("add", "app.py")
    git("commit", "-q", "--no-verify", "-m", "fix")

    assert await added_since(str(repo), base, _real_run) == []


@pytest.mark.asyncio
async def test_untracked_files_that_are_not_workflows_are_left_alone(tmp_path):
    repo, base, git = _repo(tmp_path)
    (repo / ".github" / "ISSUE_TEMPLATE").mkdir(parents=True)
    (repo / ".github" / "ISSUE_TEMPLATE" / "bug.md").write_text("# bug\n")
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "README.md").write_text("# how these run\n")
    (repo / "notes.txt").write_text("scratch\n")
    (repo / "app.py").write_text("print(2)\n")
    git("add", "app.py")
    git("commit", "-q", "--no-verify", "-m", "fix")

    assert await added_since(str(repo), base, _real_run) == []


@pytest.mark.asyncio
async def test_both_routes_are_reported_once_each(tmp_path):
    # one workflow committed, one left in the tree: the fix branch gets both.
    repo, base, git = _repo(tmp_path)
    _write_workflow(repo, "committed.yml")
    git("add", ".github/workflows/committed.yml")
    git("commit", "-q", "--no-verify", "-m", "fix")
    _write_workflow(repo, "unstaged.yml")

    found = await added_since(str(repo), base, _real_run)

    assert sorted(found) == [".github/workflows/committed.yml", ".github/workflows/unstaged.yml"]
    assert len(found) == len(set(found))


@pytest.mark.asyncio
async def test_gate_rejects_a_workflow_the_fix_left_untracked(tmp_path, green):
    run_command = _git("M\ttests/AuditTest.php\n", others=".github/workflows/ci.yml\n")

    res = await evaluate_fix(str(tmp_path), _PROP, run_command=run_command, base_ref="HEAD~1")

    assert res["passed"] is False
    assert res["checks"]["verification_stays_local"] is False
    assert ".github/workflows/ci.yml" in res["failures"]["verification_stays_local"]


@pytest.mark.asyncio
async def test_gate_is_not_tripped_by_ordinary_untracked_leftovers(tmp_path, green):
    run_command = _git("M\ttests/AuditTest.php\n",
                       others=".github/ISSUE_TEMPLATE/bug.md\nnotes.txt\nsrc/workflows/import.ts\n")

    res = await evaluate_fix(str(tmp_path), _PROP, run_command=run_command, base_ref="HEAD~1")

    assert "verification_stays_local" not in res["checks"]
    assert res["passed"] is True


@pytest.mark.asyncio
async def test_one_half_failing_does_not_take_the_other_down(tmp_path):
    # An early `return []` on the diff's exception — the shape this had before the untracked half
    # existed — silently discards a real finding from the other source.
    async def diff_explodes(argv, cwd):
        if argv[:3] == ["git", "diff", "--name-status"]:
            raise RuntimeError("bad revision")
        return ".github/workflows/ci.yml\n"

    assert await added_since(str(tmp_path), "HEAD~1", diff_explodes) == [".github/workflows/ci.yml"]

    async def ls_files_explodes(argv, cwd):
        if argv[:2] == ["git", "ls-files"]:
            raise RuntimeError("nope")
        return "A\t.github/workflows/ci.yml\n"

    assert await added_since(str(tmp_path), "HEAD~1", ls_files_explodes) == [
        ".github/workflows/ci.yml"]
