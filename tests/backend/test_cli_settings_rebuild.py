"""`cli.py cmd_settings_set` rebuilds the whole PUT body field by field: a field it writes that
SettingsBody does not have is a setting nothing reads."""
import inspect
import re


def test_every_settings_field_the_cli_rebuilds_is_actually_a_settings_field():
    from glyph import cli
    from glyph.server import SettingsBody

    src = inspect.getsource(cli.cmd_settings_set)
    body = src[src.index("{"):]
    keys = set(re.findall(r'"([a-z_0-9]+)":\s*cur\.get', body))
    unknown = keys - set(SettingsBody.model_fields)
    assert not unknown, f"the CLI writes fields SettingsBody does not have: {sorted(unknown)}"
