from glyph.tools.shell import ShellTool


def test_remote_note_explains_local_vs_remote():
    """The ssh note was a contributor on every run's prompt (REMOTE_SSH_NOTE); it now travels in the
    description of the one tool that reaches a remote machine, so it arrives wherever a shell does."""
    note = ShellTool.description.lower()
    # Names ssh as a different machine with its own filesystem.
    assert "ssh" in note
    assert "different machine" in note or "different filesystem" in note or "its own root" in note
    # Tells the model to use absolute remote paths.
    assert "absolute" in note
    # Tells the model to chain cd so the dir doesn't reset between calls.
    assert "cd " in note
    # Tells the model to announce which server it's on.
    assert "server" in note
