from glyph.agent.plan_guard import needs_plan_nudge, PLAN_NUDGE, needs_scope_nudge, SCOPE_NUDGE


def test_needs_nudge_only_when_scoped_and_no_tree():
    assert needs_plan_nudge(True, 0) is True
    assert needs_plan_nudge(True, 3) is False     # tree exists
    assert needs_plan_nudge(False, 0) is False    # not scoped → not a finished planning run
    assert needs_plan_nudge(False, 5) is False


def test_plan_nudge_text_mentions_task_write():
    assert "task_write" in PLAN_NUDGE


def test_needs_scope_nudge_only_when_started_and_incomplete():
    assert needs_scope_nudge(True, False) is True     # started, not complete
    assert needs_scope_nudge(True, True) is False      # complete
    assert needs_scope_nudge(False, False) is False    # not started (chat run)


def test_scope_nudge_text_mentions_scope_set():
    assert "scope_set" in SCOPE_NUDGE


def test_needs_engine_language_nudge():
    from glyph.agent.plan_guard import needs_engine_language_nudge
    assert needs_engine_language_nudge("unreal", "Unreal Engine 5") is True   # no language recorded
    assert needs_engine_language_nudge("unreal", "Blueprint") is False
    assert needs_engine_language_nudge("unreal", "C++") is False
    assert needs_engine_language_nudge("godot", "") is False                  # only Unreal
    assert needs_engine_language_nudge("", "anything") is False


# --- godot_shell_check_refusal: a `checks` entry cannot hide a direct Godot invocation ---

def test_refuses_the_real_captured_command():
    from glyph.agent.plan_guard import godot_shell_check_refusal
    cmd = ('GODOT="/Applications/Godot.app/Contents/MacOS/Godot"; "$GODOT" --headless --path . '
           '--check-only --script res://world/_lighting/env_setup.gd || true')
    assert godot_shell_check_refusal(cmd) != ""


def test_refuses_or_true_variants():
    from glyph.agent.plan_guard import godot_shell_check_refusal
    assert godot_shell_check_refusal(
        'godot4 --headless --path . --check-only res://test.tscn || true') != ""
    assert godot_shell_check_refusal(
        '/Applications/Godot.app/Contents/MacOS/Godot --headless --path . '
        '--script res://smoke.gd || true') != ""


def test_bare_godot_word_is_refused():
    from glyph.agent.plan_guard import godot_shell_check_refusal
    assert godot_shell_check_refusal('godot --check-only --path .') != ""
    assert godot_shell_check_refusal('godot4 --export-release "Windows Desktop" out.exe') != ""


def test_non_godot_command_is_allowed():
    from glyph.agent.plan_guard import godot_shell_check_refusal
    assert godot_shell_check_refusal("pytest -q") == ""
    assert godot_shell_check_refusal("npm test") == ""
    assert godot_shell_check_refusal("") == ""


def test_mention_of_godot_in_a_path_is_not_an_invocation():
    """Refuse an invocation, not a mention: a path that merely CONTAINS 'godot' (but does not
    end there, and is not the executed word) must be left alone."""
    from glyph.agent.plan_guard import godot_shell_check_refusal
    assert godot_shell_check_refusal("ls /Users/x/web/godot/foo") == ""
    assert godot_shell_check_refusal('echo "hello godot world"') == ""


def test_headless_or_path_alone_are_not_enough():
    """--headless and --path are common flags elsewhere; only trusted together."""
    from glyph.agent.plan_guard import godot_shell_check_refusal
    assert godot_shell_check_refusal("chromedriver --headless --port=9222") == ""
    assert godot_shell_check_refusal("rsync --path=/data /src /dst") == ""


def test_godot_path_as_an_operand_is_not_command_position():
    """Regression: this user's Godot projects live under /Users/alice/web/godot/, so a directory
    check on that path must not be refused — the word 'godot' there is an OPERAND to `test`, not
    the command being run."""
    from glyph.agent.plan_guard import godot_shell_check_refusal
    assert godot_shell_check_refusal("test -d /Users/alice/web/godot") == ""


def test_godot_in_a_flag_value_is_not_command_position():
    """Regression: a flag VALUE that happens to end in 'godot' (a test path, not the Godot
    binary) must not be refused."""
    from glyph.agent.plan_guard import godot_shell_check_refusal
    assert godot_shell_check_refusal("pytest -q --path=tests/godot") == ""


def test_leading_env_assignment_does_not_hide_the_command_word():
    """Regression: `_command_position_words` must skip a leading `NAME=value` shell assignment
    (or several in a row) rather than mistaking it for the command — otherwise the real command
    word right after it is never checked. Deliberately includes a flag (--version) that is
    neither an exclusive nor a paired Godot flag, so this only passes if the TOKEN check (not the
    flag-substring fallback) is doing the work."""
    from glyph.agent.plan_guard import godot_shell_check_refusal
    assert godot_shell_check_refusal("FOO=bar godot --headless") != ""
    assert godot_shell_check_refusal("FOO=bar godot --version") != ""
    assert godot_shell_check_refusal("ENV1=v1 ENV2=v2 godot --version") != ""


def test_assignment_prefix_does_not_reopen_a_false_positive():
    """The assignment-prefix skip must not swallow the two allowed-mention regressions above —
    an argument VALUE like --path=tests/godot is still never a prefix (it doesn't start with an
    identifier), and an operand path is still never command position at all."""
    from glyph.agent.plan_guard import godot_shell_check_refusal
    assert godot_shell_check_refusal("test -d /Users/alice/web/godot") == ""
    assert godot_shell_check_refusal("pytest -q --path=tests/godot") == ""


def test_refusal_text_names_acceptance():
    from glyph.agent.plan_guard import godot_shell_check_refusal
    msg = godot_shell_check_refusal('godot --headless --path . --check-only')
    assert "acceptance" in msg
