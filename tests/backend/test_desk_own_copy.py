"""A desk run works in its own copy and sees only the app the desk gave it (30/11: a Tester of #1 read the
person's checkout — on beta, without the fix — and reported the fix missing; then the generic verifier's
`preview` opened the project's app address, the website, and judged a screenshot of it)."""
import os

import pytest

from glyph.agent.desk_kinds import DESK_KINDS, own_copy_only
from glyph.builtin.tools import CodeSearchTool, FilesTool
from glyph.github.desk_test import test_directive as directive_for_tester
from glyph.tools.base import ToolRegistry
from glyph.tools.preview import PreviewTool
from glyph.tools.shell import ShellArgs, ShellTool, names_closed_root, runs_in_local_container

HOME = os.path.expanduser("~")
API = os.path.join(HOME, "web", "llmtest", "app", "api")
SITE = os.path.join(HOME, "web", "llmtest", "app", "site")
COPY = os.path.join(HOME, ".glyph", "desk", "o__api--fix-1")


@pytest.mark.parametrize("command", [
    f"cd {API} && git log --oneline -5", f"git -C {API} status", f"cat {SITE}/package.json",
    "cat ~/web/llmtest/app/api/composer.json", "ls $HOME/web/llmtest/app/site",
    f'bash -c "cd {API}; npm test"', "ls ../../../web/llmtest/app/api", f"diff -r . {API}/"])
def test_a_command_naming_the_persons_checkout_is_seen(command):
    assert names_closed_root(command, COPY, [API, SITE]) in (API, SITE)


@pytest.mark.parametrize("command", [
    "git log --oneline -5", "npm test", f"cat {COPY}/package.json", f"ls {API}-old", "grep -rn api .",
    "cat resources/js/app/master-switch.js"])
def test_the_copy_and_lookalike_names_are_not(command):
    assert names_closed_root(command, COPY, [API, SITE]) is None


def test_a_closed_working_directory_is_seen():
    assert names_closed_root("git log", API, [API]) == API


async def test_the_shell_refuses_a_closed_root_and_runs_the_rest(tmp_path):
    shell = ShellTool()
    shell.cwd = str(tmp_path)
    shell.closed_roots = [API]
    out = await shell.run(ShellArgs(command=f"cd {API} && git log"))
    assert out["ok"] is False and out.get("denied") and "person's own checkout" in out["stderr"]
    assert (await shell.run(ShellArgs(command="echo ok")))["stdout"].strip() == "ok"


def _registry():
    files, search = FilesTool(), CodeSearchTool()
    files.part_roots, search.part_roots = [API, SITE], [API, SITE]
    return ToolRegistry([ShellTool(), files, search, PreviewTool()])


@pytest.mark.parametrize("kind", DESK_KINDS)
def test_every_desk_kind_gets_its_copy_and_nothing_of_the_persons(kind):
    reg = _registry()
    own_copy_only(reg, {"kind": kind}, COPY, [API, SITE])
    assert reg.get("preview") is None
    assert reg.get("files").part_roots == [] and reg.get("code_search").part_roots == []
    assert reg.get("shell").closed_roots == [API, SITE]


def test_an_ordinary_chat_keeps_the_project():
    reg = _registry()
    own_copy_only(reg, {"kind": "normal"}, API, [API, SITE])
    assert reg.get("preview") is not None and reg.get("files").part_roots == [API, SITE]
    assert reg.get("shell").closed_roots == []


def test_the_local_tester_is_told_where_the_fix_is():
    text = directive_for_tester({"number": 1, "title": "t", "body": "b"}, where="locally", found="", diff="",
                                app_url="", app_reason="no app", checks=[], copy=COPY, sha="baccfbd4e8")
    assert f"The fix is committed in your working directory, `{COPY}`, at baccfbd." in text
    beta = directive_for_tester({"number": 1, "title": "t", "body": "b"}, where="on beta", found="", diff="",
                                app_url="https://beta.x", app_reason="", checks=[])
    assert "working directory" not in beta


def test_the_engine_closes_the_persons_folders_after_pointing_the_tools_at_them():
    # The engine sets `part_roots` on files and code_search for every run; a desk run's limits must come
    # after the last of those, or they are undone. Read from the source: `_run` is too big to drive here.
    import inspect

    from glyph.agent.engine import Engine
    src = inspect.getsource(Engine._run)
    last = max(src.rfind("files.part_roots = _part_roots"), src.rfind("cs.part_roots = list(_part_roots)"))
    call = src.find("own_copy_only(registry, session, work_cwd, list(_part_roots))")
    assert last > -1 and call > last


@pytest.mark.parametrize("command", [
    "docker exec acme-php-fpm php artisan test",
    "cd . && docker compose exec app phpunit",
    "docker-compose exec -T php vendor/bin/phpunit",
])
def test_local_docker_exec_is_seen(command):
    assert runs_in_local_container(command) is True


@pytest.mark.parametrize("command", [
    "docker compose ps",
    'grep -rn "docker exec" package.json',
    'echo "docker exec foo"',
    "npm test",
])
def test_non_exec_docker_and_mentions_are_not(command):
    assert runs_in_local_container(command) is False


async def test_the_shell_refuses_docker_exec_when_closed_roots_are_set(tmp_path):
    shell = ShellTool()
    shell.cwd = str(tmp_path)
    shell.closed_roots = [API]
    out = await shell.run(ShellArgs(command="docker exec acme-php-fpm php artisan test"))
    assert out["ok"] is False and out.get("denied") and "person's own checkout" in out["stderr"]
