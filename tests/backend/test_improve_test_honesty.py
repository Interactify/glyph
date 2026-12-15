"""A test that reads the file the fix just edited and asserts its new text proves nothing."""
import pytest

from glyph.improve.test_honesty import quoted_paths, restates_the_diff, vacuous_tests, vacuous_message
from glyph.improve.execute import build_fix_directive, evaluate_fix
import glyph.improve.execute as ex

# the real shape, from acme-api's Auth0ConfigTest
_VACUOUS_PHP = """<?php
class Auth0ConfigTest extends TestCase {
    public function testAuth0GuardIsDefined(): void {
        $source = file_get_contents($this->projectRoot() . '/config/auth.php');
        $this->assertStringContainsString("'driver' => 'auth0'", $source);
    }
}
"""

_REAL_PHP = """<?php
class Auth0LoginTest extends TestCase {
    public function testGuardResolves(): void {
        $guard = Auth::guard('auth0');
        $this->assertInstanceOf(Auth0Guard::class, $guard);
    }
}
"""

_VACUOUS_JS = """
import { readFileSync } from 'fs'
test('config sets redis', () => {
  const src = readFileSync('config/cache.php', 'utf8')
  expect(src).toContain("'default' => 'redis'")
})
"""


def test_finds_the_path_a_test_names():
    assert "config/auth.php" in quoted_paths(_VACUOUS_PHP)


def test_a_test_that_asserts_the_changed_file_is_vacuous():
    assert restates_the_diff(_VACUOUS_PHP, ["config/auth.php"]) == ["config/auth.php"]
    assert restates_the_diff(_VACUOUS_JS, ["config/cache.php"]) == ["config/cache.php"]


def test_a_test_that_exercises_behaviour_is_not():
    assert restates_the_diff(_REAL_PHP, ["config/auth.php"]) == []


def test_reading_a_file_the_diff_did_not_change_is_not_vacuous():
    # a fixture-loading test reads files all the time; only asserting on THIS diff is the tell
    assert restates_the_diff(_VACUOUS_PHP, ["app/Services/Billing.php"]) == []


def test_a_similar_filename_is_not_the_same_file():
    assert restates_the_diff(_VACUOUS_PHP, ["config/oauth.php"]) == []


def test_message_asks_for_behaviour_and_allows_no_test_at_all():
    msg = vacuous_message(vacuous_tests({"tests/Unit/Auth0ConfigTest.php": _VACUOUS_PHP},
                                        ["config/auth.php"]))
    assert "tests/Unit/Auth0ConfigTest.php" in msg and "config/auth.php" in msg
    assert "BEHAVIOUR" in msg
    assert "do not write a test for it" in msg


_PROP = {"id": "s1", "category": "issue", "area": "config", "title": "document the auth0 provider",
         "rationale": "unclear", "planned_change": "comment it", "tier": "subjective",
         "source": {"area": "config"}, "est_risk": "low", "status": "in_progress"}


async def _gate(tmp_path, monkeypatch, test_body):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "auth.php").write_text("<?php return [];")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "Auth0ConfigTest.php").write_text(test_body)
    changed = ["config/auth.php", "tests/Auth0ConfigTest.php"]

    async def run_command(argv, cwd):
        if argv[:3] == ["git", "diff", "--name-status"]:
            return "".join(f"M\t{c}\n" for c in changed)
        if argv[:2] == ["git", "diff"] and "--name-only" in argv:
            return "".join(c + "\n" for c in changed)
        return ""

    async def green(wd):
        return {"passed": True, "output": "ok"}
    monkeypatch.setattr(ex, "_run_test_suite", green)
    monkeypatch.setattr(ex, "_run_build_suite", green)

    async def proven(working_dir, base_ref, changed_, run_command_):
        return {"ok": True, "verdict": "proven", "tests": ["tests/Auth0ConfigTest.php"],
                "reason": "the new test fails without the fix"}
    monkeypatch.setattr(ex, "regression_check", proven)

    return await evaluate_fix(str(tmp_path), _PROP, run_command=run_command, base_ref="HEAD~1")


@pytest.mark.asyncio
async def test_gate_overturns_a_proven_verdict_when_the_test_restates_the_diff(tmp_path, monkeypatch):
    res = await _gate(tmp_path, monkeypatch, _VACUOUS_PHP)
    assert res["regression_verdict"] == "restates_the_diff"
    assert res["checks"]["regression_test"] is False       # gating for an adopted issue
    assert res["passed"] is False
    assert "config/auth.php" in res["failures"]["regression_test"]


@pytest.mark.asyncio
async def test_gate_keeps_a_proven_verdict_for_a_real_test(tmp_path, monkeypatch):
    res = await _gate(tmp_path, monkeypatch, _REAL_PHP)
    assert res["regression_verdict"] == "proven"
    assert res["passed"] is True


def test_directive_forbids_the_pattern_up_front():
    d = build_fix_directive(_PROP)
    assert "must exercise BEHAVIOUR" in d
    assert "asserts its text" in d
