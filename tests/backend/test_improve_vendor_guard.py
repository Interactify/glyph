"""A fix must not hand-patch a dependency: the change is in no diff and survives no install."""
import os
import time

import pytest

from glyph.improve.vendor_guard import (guard_message, hand_edited, install_ran,
                                        manifest_changed, touched_since)
from glyph.improve.execute import evaluate_fix
import glyph.improve.execute as ex


def _vendored(tmp_path, rel, *, mtime):
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("<?php")
    os.utime(p, (mtime, mtime))
    return p


def test_a_file_rewritten_during_the_run_is_found(tmp_path):
    started = time.time()
    _vendored(tmp_path, "vendor/laravel/framework/src/Model.php", mtime=started + 10)
    assert touched_since(str(tmp_path), started) == [
        "vendor/laravel/framework/src/Model.php".replace("/", os.sep)]


def test_a_dependency_left_alone_is_not_reported(tmp_path):
    started = time.time()
    _vendored(tmp_path, "vendor/laravel/framework/src/Model.php", mtime=started - 3600)
    assert touched_since(str(tmp_path), started) == []


def test_build_caches_churn_on_their_own_and_are_ignored(tmp_path):
    # the gate runs the project's build itself; if that tripped this check nothing would ever pass
    started = time.time()
    for rel in ("node_modules/.cache/babel/x.json", "node_modules/.bin/vite",
                "vendor/composer/autoload_real.php", "node_modules/.vite/deps/dep.js"):
        _vendored(tmp_path, rel, mtime=started + 10)
    assert touched_since(str(tmp_path), started) == []


def test_changing_the_manifest_licenses_rewriting_everything(tmp_path):
    # an upgrade legitimately rewrites half of node_modules, and says so in the tracked diff
    started = time.time()
    _vendored(tmp_path, "node_modules/lodash/index.js", mtime=started + 10)
    assert hand_edited(str(tmp_path), started, ["package.json", "package-lock.json"]) == []
    assert hand_edited(str(tmp_path), started, ["src/app.ts"]) != []


def test_manifest_detection_looks_at_the_basename_not_the_path():
    assert manifest_changed(["backend/composer.lock"]) is True
    assert manifest_changed(["src/composer-helper.php"]) is False
    assert manifest_changed([]) is False


def test_the_message_says_why_a_clean_diff_did_not_save_it():
    msg = guard_message(["vendor/laravel/framework/src/Model.php"])
    assert "vendor/laravel/framework/src/Model.php" in msg
    assert "not in the repository" in msg
    assert "discards it" in msg
    # and it must name the honest way out of the situation that produced this
    assert "broken environment" in msg


_PROP = {"id": "v1", "category": "improvement", "area": "config", "title": "document the provider",
         "rationale": "unclear", "planned_change": "comment it", "tier": "subjective",
         "source": {"area": "config"}, "est_risk": "low", "status": "in_progress"}


async def _gate(tmp_path, monkeypatch, proposal):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "auth.php").write_text("<?php")

    async def run_command(argv, cwd):
        if argv[:3] == ["git", "diff", "--name-status"]:
            return "M\tconfig/auth.php\n"
        if argv[:2] == ["git", "diff"] and "--name-only" in argv:
            return "config/auth.php\n"
        return ""

    async def green(wd):
        return {"passed": True, "output": "ok"}
    monkeypatch.setattr(ex, "_run_test_suite", green)
    monkeypatch.setattr(ex, "_run_build_suite", green)

    async def unknown(working_dir, base_ref, changed, rc):
        return {"ok": True, "verdict": "unknown", "tests": [], "reason": "no test command"}
    monkeypatch.setattr(ex, "regression_check", unknown)

    return await evaluate_fix(str(tmp_path), proposal, run_command=run_command, base_ref="HEAD~1")


@pytest.mark.asyncio
async def test_gate_rejects_a_fix_that_patched_the_framework(tmp_path, monkeypatch):
    started = time.time() - 60
    _vendored(tmp_path, "vendor/laravel/framework/src/Model.php", mtime=time.time())
    prop = {**_PROP, "source": {**_PROP["source"], "deps_started": started}}

    res = await _gate(tmp_path, monkeypatch, prop)

    # the diff was clean and scoped, the suite green — and it is rejected anyway
    assert res["checks"]["vendored_code_untouched"] is False
    assert res["passed"] is False
    assert "vendor/laravel/framework" in res["failures"]["vendored_code_untouched"]


@pytest.mark.asyncio
async def test_gate_is_silent_when_no_dependency_was_touched(tmp_path, monkeypatch):
    started = time.time() - 60
    _vendored(tmp_path, "vendor/laravel/framework/src/Model.php", mtime=started - 3600)
    prop = {**_PROP, "source": {**_PROP["source"], "deps_started": started}}

    res = await _gate(tmp_path, monkeypatch, prop)
    assert "vendored_code_untouched" not in res["checks"]
    assert res["passed"] is True


@pytest.mark.asyncio
async def test_a_proposal_from_before_the_field_existed_is_not_judged_by_it(tmp_path, monkeypatch):
    _vendored(tmp_path, "vendor/laravel/framework/src/Model.php", mtime=time.time())
    res = await _gate(tmp_path, monkeypatch, _PROP)     # no deps_started recorded
    assert "vendored_code_untouched" not in res["checks"]


def test_a_real_install_is_allowed_even_without_a_manifest_change(tmp_path):
    # restoring a broken or missing vendor/ is legitimate work, and composer says so in its own
    # bookkeeping — which a text substitution never touches
    started = time.time()
    _vendored(tmp_path, "vendor/laravel/framework/src/Model.php", mtime=started + 10)
    assert hand_edited(str(tmp_path), started, ["config/auth.php"]) != []

    _vendored(tmp_path, "vendor/composer/installed.json", mtime=started + 10)
    assert install_ran(str(tmp_path), started) is True
    assert hand_edited(str(tmp_path), started, ["config/auth.php"]) == []


def test_an_old_install_marker_does_not_excuse_a_fresh_edit(tmp_path):
    started = time.time()
    _vendored(tmp_path, "vendor/composer/installed.json", mtime=started - 3600)
    _vendored(tmp_path, "vendor/laravel/framework/src/Model.php", mtime=started + 10)
    assert install_ran(str(tmp_path), started) is False
    assert hand_edited(str(tmp_path), started, ["config/auth.php"]) != []
