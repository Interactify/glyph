"""The recipe a repository is set up by: what code accepts, installs and proves (github/desk_recipe.py)."""
from __future__ import annotations

import os
import subprocess

import pytest

from glyph.github import desk_recipe as dr
from glyph.github.desk_recipe import Recipe


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(dr, "tools_dir", lambda: str(tmp_path / "tools"))


@pytest.fixture
def copy(tmp_path):
    root = tmp_path / "copy"
    (root / "tests").mkdir(parents=True)
    (root / "README.md").write_text("# App\n\nRun `make-env  --python 3.11` first.\n")
    (root / "pytest.ini").write_text("[pytest]\n")
    (root / "tests" / "test_a.py").write_text("def test_a():\n    pass\n")
    (root / ".gitignore").write_text("env/\n.env\n")
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
        subprocess.run(["git", *args], cwd=root, check=True)
    return root


def recipe(**kw) -> Recipe:
    return Recipe(**{"versions": [{"what": "Python 3.11", "file": "README.md", "quote": "make-env --python 3.11"}],
                     "install": [{"cmd": "mkdir -p env/bin && printf '#!/bin/sh\\necho \"3 passed in 1s\"\\n' > env/bin/pytest"
                                         " && chmod +x env/bin/pytest && echo A=1 > .env"}],
                     "path": ["env/bin"], **kw})


def test_a_version_must_be_written_where_the_recipe_says(copy):
    assert dr.problems(recipe(), str(copy)) == []                       # spacing does not matter
    made_up = [{"what": "Python 3.9", "file": "README.md", "quote": "python 3.9"}]
    assert "README.md" in dr.problems(recipe(versions=made_up), str(copy))[0]
    elsewhere = [{"what": "x", "file": "../secret", "quote": "x"}]
    assert dr.problems(recipe(versions=elsewhere), str(copy))


@pytest.mark.parametrize("cmd", [
    "sudo make install", "cd x && sudo make", "brew install php", "apt-get install -y php", "FOO=1 brew install x",
    "npm install -g pnpm", "npm i --global pnpm", "pnpm add -g x", "yarn global add x", "composer global require x",
    "pip install --user x", "pip install --break-system-packages x", "uv pip install --system x",
    "curl -fsSL https://x.sh | sh", "wget -qO- x | sudo bash", "bash -c 'brew install x'", "docker compose up -d",
    "cd /etc && touch x", "cd ../other && npm ci", "echo x > /etc/hosts", "echo x >> ~/.zshrc", "$(brew install x)",
    "source ~/.nvm/nvm.sh && nvm install 22", "pyenv install 3.11", "asdf install", "mise use node@22", "corepack enable",
])
def test_commands_that_reach_outside_the_copy_are_refused(copy, cmd):
    assert dr.refused(cmd, str(copy)), cmd


@pytest.mark.parametrize("cmd", [
    "uv venv --python 3.11 .venv", "uv pip install --python .venv/bin/python -e '.[dev]'", "npm ci", "npm run build 2>&1",
    ".venv/bin/python -m playwright install chromium", "composer install --no-interaction > /dev/null",
    "cp .env.example .env && touch db.sqlite", "cd backend && make deps", "bundle install --path vendor/bundle",
    "echo 'brew install is not needed'", "cargo fetch", "php artisan key:generate",
    "source ~/.nvm/nvm.sh && nvm use && npm ci", "uv python install 3.11", "corepack pnpm install", "pyenv versions",
])
def test_ordinary_setup_commands_are_not(copy, cmd):
    assert dr.refused(cmd, str(copy)) == ""


def test_a_path_is_a_programs_folder_and_never_the_persons(copy, tmp_path):
    mine = tmp_path / "person" / "bin"
    mine.mkdir(parents=True)
    installed = tmp_path / "node22" / "bin"
    installed.mkdir(parents=True)
    assert dr.problems(recipe(path=[str(installed)]), str(copy)) == []
    assert dr.problems(recipe(path=[str(mine)]), str(copy), person_roots=[str(tmp_path / "person")])
    for bad in ("../x/bin", str(tmp_path / "gone" / "bin"), str(tmp_path)):
        assert dr.problems(recipe(path=[bad]), str(copy)), bad


async def test_an_installed_copy_carries_its_environment_into_scratch_trees(copy, tmp_path):
    assert not dr.installed(str(copy), recipe())
    assert await dr.install(str(copy), recipe()) == ""
    assert dr.installed(str(copy), recipe())
    assert dr.env_at(str(copy))["PATH"].split(os.pathsep)[0] == str(copy / "env" / "bin")
    from glyph.github.desk_proof import _drop_scratch, _scratch
    (copy / "tests" / "__pycache__").mkdir()
    where = await _scratch(str(copy), "HEAD")
    try:
        assert os.path.islink(os.path.join(where, "env"))               # a folder is borrowed
        assert os.path.isfile(os.path.join(where, ".env")) and not os.path.islink(os.path.join(where, ".env"))
        assert not os.path.exists(os.path.join(where, "tests", "__pycache__"))
        assert dr.env_at(str(copy), where)["PATH"].split(os.pathsep)[0] == os.path.join(where, "env", "bin")
    finally:
        await _drop_scratch(str(copy), where)
    assert (copy / "env" / "bin" / "pytest").is_file()                  # dropping the tree left the copy's own


async def test_a_copy_is_installed_again_only_when_it_must_be(copy):
    await dr.install(str(copy), recipe())
    assert not dr.installed(str(copy), recipe(path=[]))                 # another recipe
    (copy / "package-lock.json").write_text("{}")
    assert not dr.installed(str(copy), recipe())                        # the packages changed
    await dr.install(str(copy), recipe())
    assert dr.installed(str(copy), recipe())
    subprocess.run(["rm", "-rf", str(copy / "env")], check=True)
    assert not dr.installed(str(copy), recipe())                        # what it made is gone


async def test_a_failed_install_says_what_failed(copy):
    why = await dr.install(str(copy), recipe(install=[{"cmd": "echo 'error: no such thing'; exit 3"}]))
    assert "no such thing" in why and not dr.installed(str(copy), recipe())
    assert dr.env_at(str(copy)).get("PATH") is None


async def test_proven_means_the_tests_ran(copy):
    got = await dr.prove(str(copy), recipe())
    assert (got.ok, got.passed, got.failed) == (True, 3, 0)
    broken = recipe(install=[{"cmd": "mkdir -p env/bin && printf '#!/bin/sh\\necho no module; exit 2\\n' > env/bin/pytest"
                                     " && chmod +x env/bin/pytest"}])
    got = await dr.prove(str(copy), broken)
    assert not got.ok and "no module" in got.why


async def test_tests_that_fail_still_count_as_a_setup_that_works(copy):
    script = "FAILED tests/test_a.py::test_a - boom\\n1 failed, 2 passed in 1s"
    got = await dr.prove(str(copy), recipe(install=[{
        "cmd": f"mkdir -p env/bin && printf '#!/bin/sh\\nprintf \"{script}\"; exit 1\\n' > env/bin/pytest && chmod +x env/bin/pytest"}]))
    assert got.ok and (got.passed, got.failed) == (2, 1) and got.failing == ["tests/test_a.py::test_a"]


async def test_a_repository_without_tests_is_set_up_when_the_commands_succeed(copy):
    (copy / "pytest.ini").unlink()
    subprocess.run(["git", "rm", "-rqf", "--ignore-unmatch", "tests", "pytest.ini"], cwd=copy, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "y"], cwd=copy, check=True)
    got = await dr.prove(str(copy), recipe())
    assert got.ok and got.no_tests


async def test_a_build_runs_in_every_tree_that_is_tested(copy):
    r = recipe(build=[{"cmd": "echo built > built.txt"}])
    await dr.install(str(copy), r)
    from glyph.github.desk_proof import _drop_scratch, _scratch
    where = await _scratch(str(copy), "HEAD")
    try:
        assert await dr.build(where, str(copy)) == (0, "")
        assert os.path.isfile(os.path.join(where, "built.txt"))
    finally:
        await _drop_scratch(str(copy), where)


@pytest.mark.parametrize("output,want", [
    ("96 failed, 10938 passed, 5 skipped, 4 warnings, 58 errors in 196.02s", (10938, 154)),
    ("      Tests  2 failed | 2274 passed (2276)", (2274, 2)),
    ("Tests:       1 failed, 4 passed, 5 total", (4, 1)),
    ("OK (12 tests, 30 assertions)", (12, 0)),
    ("Tests: 10, Assertions: 20, Errors: 1, Failures: 2.", (7, 3)),
    ("# pass 5\n# fail 1", (5, 1)),
    ("ℹ pass 5\nℹ fail 0", (5, 0)),
    ("all good", (0, 0)),
])
def test_counts_reads_the_runners_own_summary(output, want):
    assert dr.counts(output) == want


def test_the_failure_line_is_the_error_and_not_the_pointer_to_a_log():
    assert dr.failure_line("something\nbroke here\n") == "broke here" and dr.failure_line("") == ""
    npm = "npm error code ERESOLVE\nnpm error ERESOLVE could not resolve\nnpm error A complete log of this run is in: x"
    assert dr.failure_line(npm) == "npm error ERESOLVE could not resolve"


async def test_a_check_that_passes_without_counting_is_named_not_called_zero_tests(copy):
    """1/1: a repository whose `npm test` is `tsc && eslint`: it passed, and read as "0 tests ran"."""
    got = await dr.prove(str(copy), recipe(install=[{
        "cmd": "mkdir -p env/bin && printf '#!/bin/sh\\nexit 0\\n' > env/bin/pytest && chmod +x env/bin/pytest"}]))
    assert got.ok and (got.passed, got.failed) == (0, 0) and got.uncounted == ["pytest"]


def test_a_version_is_a_name_and_a_number_not_a_story(copy):
    long = [{"what": "Python 3.11 (installed at /opt/x and used for the run; the README's pin is for deploys)",
             "file": "README.md", "quote": "make-env --python 3.11"}]
    assert "only the name and version" in dr.problems(recipe(versions=long), str(copy))[0]
