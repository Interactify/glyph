"""Named surfaces and the accounts used to reach them."""
import json

from glyph.knowledge.surfaces import (Account, Surface, account_for, dump, parse, public,
                                      redact, redact_obj, resolve)


def test_a_project_that_never_configured_surfaces_keeps_its_preview_url():
    # every existing project is in this state; it must behave exactly as it does today
    got = resolve("", "http://localhost:3000")
    assert got == [Surface(name="app", url="http://localhost:3000")]


def test_no_configuration_and_no_preview_url_is_no_surfaces_not_an_error():
    assert resolve("", "") == []


def test_configured_surfaces_win_over_the_preview_url():
    raw = json.dumps({"surfaces": [{"name": "backoffice", "url": "http://x.test/admin",
                                    "part": "acme-api", "account": "internal-admin"}]})
    assert resolve(raw, "http://ignored") == [
        Surface(name="backoffice", url="http://x.test/admin", part="acme-api",
                account="internal-admin")]


def test_a_surface_without_a_name_or_url_is_dropped_rather_than_half_built():
    raw = json.dumps({"surfaces": [{"name": "", "url": "http://x.test"},
                                   {"name": "ok", "url": ""},
                                   {"name": "good", "url": "http://y.test"}]})
    assert [s.name for s in resolve(raw, "")] == ["good"]


def test_unparseable_configuration_falls_back_instead_of_raising():
    assert resolve("{not json", "http://localhost:3000") == [
        Surface(name="app", url="http://localhost:3000")]


def test_an_account_is_found_by_name():
    raw = dump([], [Account(name="internal-admin", username="admin@x.test", password="s3cret",
                            sign_in_url="http://x.test/login")])
    got = account_for(raw, "internal-admin")
    assert got is not None and got.username == "admin@x.test" and got.password == "s3cret"
    assert account_for(raw, "nobody") is None


def test_the_api_view_carries_no_password():
    surfaces, accounts = parse(dump(
        [Surface(name="app", url="http://x.test", account="internal-admin")],
        [Account(name="internal-admin", username="admin@x.test", password="s3cret")]))
    view = public(surfaces, accounts)
    assert view["accounts"][0]["username"] == "admin@x.test"
    assert "password" not in view["accounts"][0]
    assert view["accounts"][0]["has_password"] is True
    assert "s3cret" not in json.dumps(view)


def test_redaction_removes_every_password_from_text():
    accounts = [Account(name="a", username="u", password="s3cret"),
                Account(name="b", username="u2", password="hunter2")]
    out = redact("logged in with s3cret then hunter2", accounts)
    assert "s3cret" not in out and "hunter2" not in out
    assert out == "logged in with [redacted] then [redacted]"


def test_redaction_leaves_text_alone_when_there_is_nothing_to_hide():
    assert redact("nothing secret here", []) == "nothing secret here"
    assert redact("", [Account(name="a", username="u", password="s3cret")]) == ""


def test_an_empty_password_never_redacts_the_whole_document():
    # an account half-filled in the UI must not turn every character into [redacted]
    assert redact("hello", [Account(name="a", username="u", password="")]) == "hello"


def test_a_password_that_contains_another_is_redacted_whole():
    # order-dependent leakage: replacing the shorter one first left "word123" behind
    short = Account(name="a", username="u", password="pass")
    long = Account(name="b", username="u2", password="password123")
    text = "the password123 is secret"
    for accounts in ([short, long], [long, short]):
        out = redact(text, accounts)
        assert out == "the [redacted] is secret", f"leaked with order {[a.name for a in accounts]}"


def test_redaction_survives_characters_json_would_escape():
    # scrubbing json.dumps output let these through: the escaped form never matched the raw password
    for pw in ['he"llo', "back\\slash", "tab\there"]:
        accounts = [Account(name="a", username="u", password=pw)]
        out = redact_obj({"ok": True, "text": f"the page echoed {pw} back"}, accounts)
        assert pw not in out["text"], f"leaked {pw!r}"
        assert out["text"] == "the page echoed [redacted] back"


def test_redact_obj_walks_nested_structures_and_leaves_non_strings_alone():
    accounts = [Account(name="a", username="u", password="s3cret")]
    out = redact_obj({"n": 1, "ok": True, "items": ["s3cret", {"deep": "s3cret"}], "none": None},
                     accounts)
    assert out == {"n": 1, "ok": True, "items": ["[redacted]", {"deep": "[redacted]"}], "none": None}


def test_redact_obj_scrubs_a_password_nested_in_a_tuple_and_keeps_it_a_tuple():
    # redact_obj only recursed into dict/list and returned everything else untouched — a string
    # inside a tuple escaped redaction entirely. Its whole job is that nothing leaves unscrubbed, so
    # a tuple must come out redacted, and still a tuple (silently downgrading it to a list is its own
    # bug — a caller that pattern-matches or unpacks the tuple would break).
    accounts = [Account(name="a", username="u", password="s3cret")]
    out = redact_obj(("logged in with s3cret", {"deep": "s3cret"}), accounts)
    assert out == ("logged in with [redacted]", {"deep": "[redacted]"})
    assert isinstance(out, tuple)


def test_dump_and_parse_round_trip():
    surfaces = [Surface(name="app", url="http://x.test", part="p", account="a")]
    accounts = [Account(name="a", username="u", password="p", sign_in_url="http://x.test/login")]
    assert parse(dump(surfaces, accounts)) == (surfaces, accounts)
