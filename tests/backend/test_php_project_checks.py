"""PHP's test and analysis commands, without which a Laravel repo has no suite layer at all.

The gap this closes: acme-api was detected as having one check — `npm run production`, from
the asset pipeline in its package.json — so the gate's suite layer passed having run nothing, and
every PHPUnit file the improve loop wrote for it sat unexecuted.
"""
from glyph.agent.accept_runner import detect_project_checks
from glyph.improve.execute import _build_checks, _test_checks


def _laravel(tmp_path, *, phpunit=True, pest=False, config=True, artisan=True, autoload=True):
    (tmp_path / "composer.json").write_text('{"require": {"laravel/framework": "^8.0"}}')
    if config:
        (tmp_path / "phpunit.xml").write_text("<phpunit/>")
    if artisan:
        (tmp_path / "artisan").write_text("#!/usr/bin/env php")
    vb = tmp_path / "vendor" / "bin"
    if phpunit or pest or autoload:
        vb.mkdir(parents=True)
        (tmp_path / "vendor" / "autoload.php").write_text("<?php")
    if phpunit:
        (vb / "phpunit").write_text("#!/usr/bin/env php")
    if pest:
        (vb / "pest").write_text("#!/usr/bin/env php")
    return str(tmp_path)


def test_phpunit_is_detected_and_counts_as_the_test_suite(tmp_path):
    root = _laravel(tmp_path)
    assert [c["cmd"] for c in detect_project_checks(root)] == ["php vendor/bin/phpunit"]
    # the whole point: it lands on the TEST side of the gate, not the build side
    assert [c["name"] for c in _test_checks(root)] == ["phpunit tests"]
    assert _build_checks(root) == []


def test_pest_wins_over_phpunit(tmp_path):
    # a Pest project ships vendor/bin/phpunit too; running that executes through the wrong front end
    root = _laravel(tmp_path, pest=True)
    assert [c["cmd"] for c in detect_project_checks(root)] == ["php vendor/bin/pest"]
    assert [c["name"] for c in _test_checks(root)] == ["pest tests"]


def test_no_runner_installed_means_no_check_rather_than_a_red_one(tmp_path):
    # composer.json and phpunit.xml are in git; vendor/ is not. A check that cannot run fails
    # identically to one that failed, so it must not be emitted.
    root = _laravel(tmp_path, phpunit=False, autoload=False, artisan=False)
    assert detect_project_checks(root) == []


def test_artisan_is_the_last_resort_when_there_is_no_phpunit_config(tmp_path):
    root = _laravel(tmp_path, phpunit=False, config=False)
    assert [c["cmd"] for c in detect_project_checks(root)] == ["php artisan test"]
    assert [c["name"] for c in _test_checks(root)] == ["artisan test"]


def test_a_non_php_project_never_gets_php_checks(tmp_path):
    # a JS repo that happens to have a vendor/ directory is not a composer project
    (tmp_path / "vendor" / "bin").mkdir(parents=True)
    (tmp_path / "vendor" / "bin" / "phpunit").write_text("x")
    (tmp_path / "phpunit.xml").write_text("<phpunit/>")
    assert detect_project_checks(str(tmp_path)) == []


def test_analysers_are_build_checks_not_test_checks(tmp_path):
    root = _laravel(tmp_path)
    (tmp_path / "phpstan.neon").write_text("parameters:")
    (tmp_path / "vendor" / "bin" / "phpstan").write_text("#!/usr/bin/env php")
    (tmp_path / "psalm.xml").write_text("<psalm/>")
    (tmp_path / "vendor" / "bin" / "psalm").write_text("#!/usr/bin/env php")

    assert [c["name"] for c in _test_checks(root)] == ["phpunit tests"]
    assert [c["name"] for c in _build_checks(root)] == ["phpstan", "psalm"]


def test_an_analyser_without_its_config_is_not_adopted_on_the_project_s_behalf(tmp_path):
    root = _laravel(tmp_path)
    (tmp_path / "vendor" / "bin" / "phpstan").write_text("x")   # pulled in as someone's dependency
    assert [c["name"] for c in detect_project_checks(root)] == ["phpunit tests"]


def test_a_laravel_repo_with_an_asset_pipeline_gets_both(tmp_path):
    # exactly acme-api's shape: package.json for Mix, composer.json for the application
    root = _laravel(tmp_path)
    (tmp_path / "package.json").write_text('{"scripts": {"production": "mix --production"}}')
    assert [c["name"] for c in _test_checks(root)] == ["phpunit tests"]
    assert [c["name"] for c in _build_checks(root)] == ["npm production"]


# ---------------------------------------------------------------------------
# Where the commands run. A repo that describes its runtime in a compose file has
# said where its code runs, and the developer's laptop is not it.
# ---------------------------------------------------------------------------

_COMPOSE = """\
services:
    mysql:
      image: mysql:8.0
      volumes:
        - .:/application
    webserver:
      image: nginx:alpine
      volumes:
        - .:/application
    php-fpm:
      build: phpdocker/php-fpm
      working_dir: /application
      volumes:
        - .:/application
"""


def test_the_suite_runs_in_the_container_the_project_defines(tmp_path):
    root = _laravel(tmp_path)
    (tmp_path / "docker-compose.yml").write_text(_COMPOSE)
    assert [c["cmd"] for c in _test_checks(root)] == [
        "docker compose exec -T -w /application php-fpm php vendor/bin/phpunit"]


def test_a_service_that_only_serves_the_code_is_not_where_php_runs(tmp_path):
    # nginx mounts exactly the same volume and has no PHP in it
    root = _laravel(tmp_path)
    (tmp_path / "docker-compose.yml").write_text(
        "services:\n  webserver:\n    image: nginx:alpine\n    volumes:\n      - .:/application\n")
    assert [c["cmd"] for c in _test_checks(root)] == ["php vendor/bin/phpunit"]


def test_a_php_service_without_the_code_mounted_is_not_used(tmp_path):
    # the container has PHP but not this repo in it — running the suite there tests nothing
    root = _laravel(tmp_path)
    (tmp_path / "docker-compose.yml").write_text(
        "services:\n  php-fpm:\n    image: php:8-fpm\n    volumes:\n      - cache:/tmp\n")
    assert [c["cmd"] for c in _test_checks(root)] == ["php vendor/bin/phpunit"]


def test_long_form_volume_syntax_is_understood(tmp_path):
    root = _laravel(tmp_path)
    (tmp_path / "compose.yaml").write_text(
        "services:\n  php:\n    image: php:8-fpm\n    volumes:\n"
        "      - type: bind\n        source: .\n        target: /srv/app\n")
    assert [c["cmd"] for c in _test_checks(root)] == [
        "docker compose exec -T -w /srv/app php php vendor/bin/phpunit"]


def test_a_mount_mode_suffix_does_not_confuse_the_target(tmp_path):
    root = _laravel(tmp_path)
    (tmp_path / "docker-compose.yml").write_text(
        "services:\n  php-fpm:\n    image: php:8-fpm\n    volumes:\n      - .:/application:cached\n")
    assert "-w /application php-fpm" in _test_checks(root)[0]["cmd"]


def test_analysers_run_in_the_container_too(tmp_path):
    root = _laravel(tmp_path)
    (tmp_path / "docker-compose.yml").write_text(_COMPOSE)
    (tmp_path / "phpstan.neon").write_text("parameters:")
    (tmp_path / "vendor" / "bin" / "phpstan").write_text("x")
    assert _build_checks(root)[0]["cmd"] == (
        "docker compose exec -T -w /application php-fpm php vendor/bin/phpstan analyse --no-progress")


def test_an_unreadable_compose_file_falls_back_instead_of_raising(tmp_path):
    root = _laravel(tmp_path)
    (tmp_path / "docker-compose.yml").write_text("services: [this is not a mapping\n  - {{{")
    assert [c["cmd"] for c in _test_checks(root)] == ["php vendor/bin/phpunit"]
