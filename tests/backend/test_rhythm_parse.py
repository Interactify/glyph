"""A rhythm the person says in words, parsed in code (knowledge/rhythm.py).

A time the words did not say is assumed and said out loud; a frequency the words did not say is never
assumed — the parse says what is missing. Next fires keep LOCAL time across daylight saving.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from glyph.knowledge.rhythm import Rhythm, Unparsed, local_tz, next_fire, parse_rhythm

CPH = "Europe/Copenhagen"

PHRASES = [
    # (words, kind, weekdays, at, every_seconds, day_of_month)
    ("look for ideas every Monday morning", "weekly", (0,), (8, 0), 0, 0),
    ("hver fredag kl. 16", "weekly", (4,), (16, 0), 0, 0),
    ("every 2 hours", "interval", (), None, 7200, 0),
    ("every night", "daily", (), (2, 0), 0, 0),
    ("every day at 07:30", "daily", (), (7, 30), 0, 0),
    ("daily at 7am", "daily", (), (7, 0), 0, 0),
    ("hver dag kl 7.30", "daily", (), (7, 30), 0, 0),
    ("dagligt om aftenen", "daily", (), (19, 0), 0, 0),
    ("mondays and thursdays at 7 pm", "weekly", (0, 3), (19, 0), 0, 0),
    ("mandage og torsdage om eftermiddagen", "weekly", (0, 3), (14, 0), 0, 0),
    ("weekdays at noon", "weekly", (0, 1, 2, 3, 4), (12, 0), 0, 0),
    ("på hverdage kl. 9", "weekly", (0, 1, 2, 3, 4), (9, 0), 0, 0),
    ("every weekend morning", "weekly", (5, 6), (8, 0), 0, 0),
    ("i weekenden", "weekly", (5, 6), (8, 0), 0, 0),
    ("every week", "weekly", (0,), (8, 0), 0, 0),
    ("ugentligt kl 10", "weekly", (0,), (10, 0), 0, 0),
    ("hver uge", "weekly", (0,), (8, 0), 0, 0),
    ("every month", "monthly", (), (8, 0), 0, 1),
    ("hver måned", "monthly", (), (8, 0), 0, 1),
    ("månedligt om morgenen", "monthly", (), (8, 0), 0, 1),
    ("every hour", "interval", (), None, 3600, 0),
    ("hver time", "interval", (), None, 3600, 0),
    ("every 30 minutes", "interval", (), None, 1800, 0),
    ("hver 2. time", "interval", (), None, 7200, 0),
    ("hver 3 timer", "interval", (), None, 10800, 0),
    ("hvert 15. minut", "interval", (), None, 900, 0),
    ("every sunday evening", "weekly", (6,), (19, 0), 0, 0),
    ("hver lørdag kl. 11", "weekly", (5,), (11, 0), 0, 0),
    ("every tuesday at 6:45", "weekly", (1,), (6, 45), 0, 0),
    ("hver onsdag", "weekly", (2,), (8, 0), 0, 0),
]


@pytest.mark.parametrize("words,kind,days,at,every,dom", PHRASES)
def test_the_parse_table(words, kind, days, at, every, dom):
    r = parse_rhythm(words, tz=CPH)
    assert isinstance(r, Rhythm), (words, r)
    assert r.kind == kind
    assert r.weekdays == days
    if at is not None:
        assert r.at == at
    assert r.every_seconds == every
    assert r.day_of_month == dom
    assert r.words == words and r.tz == CPH


def test_a_day_without_a_time_assumes_eight_and_says_so():
    r = parse_rhythm("every Monday", tz=CPH)
    assert r.at == (8, 0)
    assert r.assumed == ("time of day: 08:00",)
    assert r.describe() == ("Mondays at 08:00 (Europe/Copenhagen) — you did not say a time; "
                            "08:00 assumed")


def test_a_said_time_assumes_nothing():
    r = parse_rhythm("look for ideas every Monday morning", tz=CPH)
    assert r.assumed == ()
    assert r.describe() == "Mondays at 08:00 (Europe/Copenhagen)"


def test_every_week_says_which_day_it_assumed():
    r = parse_rhythm("every week", tz=CPH)
    assert "day: Monday" in r.assumed
    assert "you did not say a day; Monday assumed" in r.describe()


@pytest.mark.parametrize("words,missing", [
    ("sometimes", "how often"),
    ("at 8", "how often"),
    ("kl. 9", "how often"),
    ("twice a week", "which days"),
    ("to gange om ugen", "which days"),
    ("purple elephants", "the words were not understood"),
    ("", "the words were not understood"),
])
def test_words_that_name_no_frequency_are_never_guessed(words, missing):
    r = parse_rhythm(words, tz=CPH)
    assert isinstance(r, Unparsed)
    assert r.missing == missing and r.words == words


def test_an_interval_below_a_minute_is_not_a_rhythm():
    assert isinstance(parse_rhythm("every 10 seconds", tz=CPH), Unparsed)


@pytest.mark.parametrize("words", [
    "every day at 25:00",
    "every day at 12:60",
    "every day at 25",
    "every day 25:00",
    "every day at 13 pm",
    "every day at 0 am",
])
def test_an_impossible_time_is_asked_back_instead_of_defaulted(words):
    r = parse_rhythm(words, tz=CPH)
    assert isinstance(r, Unparsed), (words, r)
    assert r.missing == "a valid time of day"


def test_json_round_trip():
    r = parse_rhythm("mondays and thursdays at 7 pm", tz=CPH)
    assert Rhythm.from_json(r.to_json()) == r


def _local(ts: float, tz=CPH) -> datetime:
    return datetime.fromtimestamp(ts, ZoneInfo(tz))


def test_next_fire_keeps_local_time_across_dst():
    r = parse_rhythm("every Monday morning", tz=CPH)
    fired = datetime(2026, 10, 24, 8, 0, tzinfo=ZoneInfo(CPH)).timestamp()   # a Saturday, CEST
    nxt = _local(next_fire(r, fired))
    assert (nxt.year, nxt.month, nxt.day, nxt.hour, nxt.minute) == (2026, 10, 26, 8, 0)
    assert nxt.utcoffset().total_seconds() == 3600                           # CET, after the switch


def test_next_fire_is_strictly_after():
    r = parse_rhythm("every day at 08:00", tz=CPH)
    at8 = datetime(2026, 9, 25, 8, 0, tzinfo=ZoneInfo(CPH)).timestamp()
    assert _local(next_fire(r, at8)).day == 26
    assert _local(next_fire(r, at8 - 60)).day == 25


def test_next_fire_monthly_and_interval():
    r = parse_rhythm("every month", tz=CPH)
    t = datetime(2026, 9, 25, 9, 0, tzinfo=ZoneInfo(CPH)).timestamp()
    nxt = _local(next_fire(r, t))
    assert (nxt.month, nxt.day, nxt.hour) == (10, 1, 8)
    i = parse_rhythm("every 2 hours", tz=CPH)
    assert next_fire(i, 1000.0) == 1000.0 + 7200


def test_local_tz_reads_the_tz_variable(monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    assert local_tz() == "America/New_York"
    monkeypatch.setenv("TZ", "Not/AZone")
    assert local_tz() != "Not/AZone"


def test_a_utc_rhythm_says_utc():
    r = parse_rhythm("every day at 9", tz="UTC")
    assert "(UTC)" in r.describe()


# ---- final review I4: only what it fully understands; everything else is asked back --------------

@pytest.mark.parametrize("words,asks_about", [
    ("every day except weekends", "except"),
    ("hver dag undtagen weekenden", "undtagen"),
    ("every weekday except friday", "except"),
    ("not on mondays, every tuesday", "not"),
    ("aldrig om mandagen, hver tirsdag", "aldrig"),
    ("every other Monday", "every other"),
    ("hver anden mandag", "hver anden"),
    ("fortnightly on fridays", "fortnightly"),
    ("hver dag fra i morgen", "i morgen"),
    ("every day from tomorrow", "tomorrow"),
    ("every monday until christmas", "until"),
    ("every monday at 8 for 3 weeks", "3"),
])
def test_words_it_does_not_fully_understand_are_asked_back_never_guessed(words, asks_about):
    r = parse_rhythm(words, tz=CPH)
    assert isinstance(r, Unparsed), (words, r)
    assert r.missing == f"what '{asks_about}' means here"


@pytest.mark.parametrize("words", ["kig efter idéer hver morgen når jeg har fri",
                                   "every morning when the sun is up"])
def test_fri_and_sun_are_not_days_unless_they_are_whole_day_words(words):
    r = parse_rhythm(words, tz=CPH)
    assert isinstance(r, Rhythm) and r.kind == "daily" and r.weekdays == ()
    assert r.at == (8, 0) and r.assumed == ()


def test_abbreviations_are_not_days():
    assert isinstance(parse_rhythm("every fri", tz=CPH), Unparsed)
    assert parse_rhythm("every friday", tz=CPH).weekdays == (4,)


def test_an_english_at_seven_says_it_assumed_the_morning():
    r = parse_rhythm("every day at 7", tz=CPH)
    assert r.at == (7, 0) and r.assumed == ("am/pm: 07:00",)
    assert "you did not say am or pm; 07:00 assumed" in r.describe()
    assert parse_rhythm("every day at 7 pm", tz=CPH).assumed == ()
    assert parse_rhythm("every day at 19:00", tz=CPH).assumed == ()
    assert parse_rhythm("hver dag kl. 7", tz=CPH).assumed == ()        # a 24-hour clock
