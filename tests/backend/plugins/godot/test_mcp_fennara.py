"""Parsing what Fennara says about itself. The samples are real 0.4.2 output."""
import os

from glyph.plugins.godot.fennara import binding_problem, connected_projects, is_connected

STATUS = r"""Tool: fennara_status
Status: success
MCP server: fennara-mcp 0.4.2
Daemon: connected
Daemon version: 0.4.2
Godot plugin: connected
Active project: uo38
Active project path: /Users/alice/web/godot/uo-38/uo-38/
Connected projects: 1
1. uo38 (active)
   Path: /Users/alice/web/godot/uo-38/uo-38/
   Session: /Users/alice/web/godot/uo-38/uo-38/#12103
   Godot: 4.7-stable \(official\)
   Plugin: 0.4.2
Editor filesystem: ready
"""


def test_the_connected_paths_come_back_without_their_trailing_slash():
    assert connected_projects(STATUS) == [os.path.realpath("/Users/alice/web/godot/uo-38/uo-38")]


def test_the_active_project_path_line_is_not_mistaken_for_a_connected_one():
    # "Active project path:" would match a sloppy "path:" search and double-count.
    assert len(connected_projects(STATUS)) == 1


def test_a_project_is_connected_with_or_without_a_trailing_slash():
    assert is_connected(STATUS, "/Users/alice/web/godot/uo-38/uo-38") is True
    assert is_connected(STATUS, "/Users/alice/web/godot/uo-38/uo-38/") is True


def test_a_different_project_is_not_connected():
    assert is_connected(STATUS, "/Users/alice/web/godot/other") is False


def test_an_empty_root_is_never_connected():
    assert is_connected(STATUS, "") is False


def test_no_connected_projects_reads_as_none():
    assert connected_projects("Connected projects: 0\n") == []


def test_binding_problems_are_named():
    assert binding_problem("Error: bound_project_not_connected") == "not_connected"
    assert binding_problem("Status: failed\nambiguous_project_binding") == "ambiguous"
    assert binding_problem(STATUS) == ""
    assert binding_problem("") == ""


# Real output captured mid-session (spec: "fixing a blind spot found by running the system for
# real"): Godot's own "project changed on disk — reload?" prompt was accepted, which hot-reloaded
# Fennara's native extension and killed the daemon connection. The Godot editor kept running and
# the Fennara MCP server process kept running — only the socket between them was gone.
DAEMON_DOWN_ERROR = (
    "Tool: project_settings\nStatus: failed\n"
    "Error: Open a Godot project with Fennara enabled. (Connection refused (os error 61))"
)


def test_the_captured_daemon_down_error_is_classified():
    assert binding_problem(DAEMON_DOWN_ERROR) == "daemon_down"


def test_fennaras_sentence_alone_with_no_socket_error_text_is_still_daemon_down():
    # Fennara's own wording is the ONLY signal daemon_down needs — no accompanying errno text
    # required.
    assert binding_problem("Open a Godot project with Fennara enabled.") == "daemon_down"


def test_daemon_down_is_not_case_sensitive():
    assert binding_problem("OPEN A GODOT PROJECT WITH FENNARA ENABLED.") == "daemon_down"


# CRITICAL (found on review): a bare "Connection refused" is NOT Fennara's word — it's the OS's.
# `run_scene_edit_script` executes the user's OWN GDScript inside the editor, and this repo ships
# multiplayer/networking skills: a script whose own socket connect fails (e.g. a client's
# `peer.connect_to_host()` finding no server listening) produces Godot's generic
# "Connection refused" with no mention of Fennara anywhere. That must NOT be reclassified as a
# dead daemon — the two faults call for opposite advice, and misdiagnosing a user's own bug as a
# dead daemon risks sending a person to restart their editor (losing unsaved scene edits) over an
# error that had nothing to do with Fennara.
def test_a_bare_connection_refused_with_no_fennara_marker_is_not_daemon_down():
    assert binding_problem("ConnectionError: Connection refused (os error 61)") == ""


def test_a_users_own_script_socket_error_is_not_mistaken_for_a_dead_daemon():
    # A realistic run_scene_edit_script failure: the game's OWN networking code failed to
    # connect, surfaced by Godot exactly the way a dead Fennara daemon would be — except there is
    # no Fennara sentence anywhere in it.
    text = (
        "Tool: run_scene_edit_script\nStatus: failed\n"
        "Error: SCRIPT ERROR: Connection refused (os error 61)\n"
        "  at res://scripts/network_manager.gd:42 in function _on_connect_pressed"
    )
    assert binding_problem(text) == ""


def test_a_structured_sentinel_token_wins_over_a_co_occurring_daemon_down_sentence():
    # Deliberate order: "ambiguous_project_binding" and "bound_project_not_connected" are
    # structured tokens Fennara/the MCP layer control precisely, so they are checked BEFORE
    # daemon_down's sentence match. A text that happens to carry both (e.g. a re-wrapped/rethrown
    # error) must still be classified by the specific token, not the daemon_down sentence riding
    # along with it.
    text_with_both_ambiguous = (
        "ambiguous_project_binding\nOpen a Godot project with Fennara enabled. "
        "(Connection refused (os error 61))"
    )
    assert binding_problem(text_with_both_ambiguous) == "ambiguous"
    text_with_both_not_connected = (
        "bound_project_not_connected\nOpen a Godot project with Fennara enabled. "
        "(Connection refused (os error 61))"
    )
    assert binding_problem(text_with_both_not_connected) == "not_connected"


def test_daemon_down_does_not_shadow_the_existing_classifications():
    assert binding_problem("Error: bound_project_not_connected") == "not_connected"
    assert binding_problem("Status: failed\nambiguous_project_binding") == "ambiguous"


# CRLF: Fennara runs on Windows (provision.py's fennara_launcher() has a win32 branch), where the
# daemon's own output is plausibly CRLF-terminated. `$` in MULTILINE mode matches only right
# before "\n", never before "\r\n" as a unit, so a trailing "\r" would otherwise ride along into
# the captured path unless the regex's trailing class also accepts it.
CRLF_STATUS = STATUS.replace("\n", "\r\n")


def test_a_crlf_status_text_still_resolves_the_connected_path():
    assert connected_projects(CRLF_STATUS) == [os.path.realpath("/Users/alice/web/godot/uo-38/uo-38")]


def test_a_project_is_connected_under_crlf_status_text():
    assert is_connected(CRLF_STATUS, "/Users/alice/web/godot/uo-38/uo-38") is True
