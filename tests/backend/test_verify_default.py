"""Verify is opt-in in the chat composer, and turning it off must not disarm dispatched runs.

`verify_before_done` used to do two jobs at once: seed the composer's per-message Verify toggle AND
decide whether a verifier object was constructed at all. That made "I don't want my questions
verified" silently strip the verifier from improve fix runs, plan leaves and github runs — which ask
for verification explicitly via WorkItem.verify. These two meanings are now separate."""
import glyph.server as server


def test_the_shipped_default_is_off_so_asking_a_question_needs_no_toggling():
    """The API contract's default — what a client that omits the field gets."""
    assert server.SettingsBody(base_url="x", model="m").verify_before_done is False


def test_a_dispatched_run_still_gets_a_verifier_when_the_composer_default_is_off(monkeypatch):
    """The setting is the composer's default, not a global kill switch."""
    monkeypatch.setitem(server.LLM_SETTINGS, "verify_before_done", False)
    assert server.verifier_available() is True


def test_the_verifier_is_available_regardless_of_the_setting(monkeypatch):
    monkeypatch.setitem(server.LLM_SETTINGS, "verify_before_done", True)
    assert server.verifier_available() is True
