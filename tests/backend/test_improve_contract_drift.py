"""What the OTHER repositories still read after this change removed a name."""
import pytest

from glyph.improve.contract_drift import (anchored_names, anchors_for, drift_message, find_drift,
                                          is_source, readers_on_line, removed_names)

# the real shape of merged PR #118 on acme-api
_DIFF = """diff --git a/app/Renderqueuevalue.php b/app/Renderqueuevalue.php
--- a/app/Renderqueuevalue.php
+++ b/app/Renderqueuevalue.php
@@ -7,3 +7,3 @@
-    protected $fillable = ['renderqueue_id', 'key', 'value'];
+    protected $fillable = ['renderqueue_id', 'key', 'payload'];
"""


def test_anchor_is_the_entity_the_file_is_about():
    assert anchors_for("app/Renderqueuevalue.php") == {"renderqueuevalue"}
    assert "renderqueuevalues" in anchors_for(
        "database/migrations/2026_09_02_rename_renderqueuevalues_value_to_payload.php")


def test_boilerplate_and_short_words_are_not_anchors():
    assert anchors_for("database/migrations/2019_01_19_create_table.php") == set()
    assert anchors_for("app/User.php") == set()          # too common to anchor anything


def test_removed_names_ignores_what_was_only_moved():
    assert removed_names(_DIFF) == {"app/Renderqueuevalue.php": {"value"}}
    moved = ("+++ b/a.php\n-    $x = ['alpha', 'beta'];\n+    $x = ['beta', 'alpha'];\n")
    assert removed_names(moved) == {}


def test_names_are_paired_with_the_file_they_came_from():
    # the bug the first measurement exposed: `subtitles` from one page must not license a search for
    # `value` removed from an unrelated model
    by_file = {"app/Renderqueuevalue.php": {"value"},
               "resources/js/pages/subtitles.js": {"srtText"}}
    assert anchored_names(by_file) == {"renderqueuevalue": {"value"},
                                       "subtitles": {"srtText"}}


def test_a_reader_needs_both_the_entity_and_the_name_on_one_line():
    hit = "returnData = data.renderqueuevalues[key].value;"
    assert readers_on_line(hit, {"renderqueuevalue"}, {"value"}) == {"value"}
    assert readers_on_line("const value = 1", {"renderqueuevalue"}, {"value"}) == set()
    assert readers_on_line("data.renderqueuevalues[i].payload", {"renderqueuevalue"}, {"value"}) == set()


def test_word_boundaries_hold():
    assert readers_on_line("x.renderqueuevalue.valueOf()", {"renderqueuevalue"}, {"value"}) == set()


def test_only_files_a_program_reads_are_searched():
    assert is_source("src/app/acme.js") is True
    assert is_source("testproject/colotest/Template.aepx") is False   # the 37 false positives
    assert is_source("node_modules/x/index.js") is False
    assert is_source("dist/bundle.min.js") is False


@pytest.mark.asyncio
async def test_finds_the_sibling_that_still_reads_the_old_name():
    async def run_command(argv, cwd):
        if argv[:2] == ["git", "grep"] and argv[-1] == "renderqueuevalue":
            return ("src/acme.js:312:    returnData = data.renderqueuevalues[key].value;\n"
                    "src/other.js:9:    const rows = data.renderqueuevalues\n"
                    "assets/Template.aepx:3905:    <string>x.value</string> renderqueuevalues\n")
        return ""

    rows = await find_drift(["app/Renderqueuevalue.php"], _DIFF,
                            {"render-v2": "/repos/render-v2"},
                            run_command=run_command, own_part="api")
    assert rows == [{"part": "render-v2", "file": "src/acme.js", "line": "312",
                     "name": "value",
                     "text": "returnData = data.renderqueuevalues[key].value;"}]


@pytest.mark.asyncio
async def test_a_common_word_anchor_is_dropped_rather_than_reported():
    # 61 hits for the anchor means it is a word, not the name of a thing in that repository
    noisy = "".join(f"src/f{i}.js:{i}:  renderqueuevalue x.value\n" for i in range(61))

    async def run_command(argv, cwd):
        return noisy

    assert await find_drift(["app/Renderqueuevalue.php"], _DIFF, {"b": "/repos/b"},
                            run_command=run_command) == []


@pytest.mark.asyncio
async def test_the_repository_being_fixed_is_not_searched():
    async def run_command(argv, cwd):
        raise AssertionError("must not search its own repository")

    assert await find_drift(["app/Renderqueuevalue.php"], _DIFF, {"api": "/repos/api"},
                            run_command=run_command, own_part="api") == []


@pytest.mark.asyncio
async def test_an_unsearchable_repository_reports_nothing_rather_than_failing():
    async def run_command(argv, cwd):
        raise RuntimeError("not a git repository")

    assert await find_drift(["app/Renderqueuevalue.php"], _DIFF, {"b": "/repos/b"},
                            run_command=run_command) == []


def test_message_names_the_readers_and_says_it_is_not_a_rejection():
    msg = drift_message([{"part": "render-v2", "file": "src/acme.js", "line": "312",
                          "name": "value", "text": "data.renderqueuevalues[key].value"}])
    assert "src/acme.js:312" in msg and "`value`" in msg
    assert "not a rejection" in msg
