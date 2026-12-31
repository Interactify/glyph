"""A rhythm the person sets in words ("look for ideas every Monday morning"), parsed in CODE.

Nothing here is a model's reading: the vocabulary is data (English and Danish), the parse is regular
expressions over it, and the next fire is computed with the stdlib `zoneinfo` so a Monday 08:00
stays 08:00 local on both sides of a daylight-saving switch.

Three rules carry the design:
- A time of day the words did not say is ASSUMED (08:00 for a day; 07:00 rather than 19:00 for an
  English "at 7") and said out loud in `assumed` and `describe()` — one fewer question, and the
  person corrects it in words.
- A FREQUENCY the words did not say is never assumed: the parse returns `Unparsed` with what is
  missing, and the caller asks the person.
- Only patterns it fully understands are accepted. An exception or a negation ("except",
  "undtagen", "not", "ikke"), a skip ("every other", "hver anden"), a relative day ("tomorrow",
  "i morgen") or a number it did not read makes it ask back what was meant — it never reads such
  words as something else (final review I4: "every day except weekends" had read as "Weekends").

Pure, no I/O except `local_tz()` (the TZ variable, else the /etc/localtime link).
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MIN_INTERVAL = 60
DEFAULT_AT = (8, 0)

DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
#: Each weekday's words: English singular/plural, Danish forms (mandag, mandage, mandagen, …).
#: Whole day words only — no abbreviations: "fri" is Danish for "off" and "sun" is the sun.
WEEKDAY_WORDS: dict[int, tuple[str, ...]] = {
    0: (r"mondays?", r"mandag(?:e|en|ene)?"),
    1: (r"tuesdays?", r"tirsdag(?:e|en|ene)?"),
    2: (r"wednesdays?", r"onsdag(?:e|en|ene)?"),
    3: (r"thursdays?", r"torsdag(?:e|en|ene)?"),
    4: (r"fridays?", r"fredag(?:e|en|ene)?"),
    5: (r"saturdays?", r"lørdag(?:e|en|ene)?"),
    6: (r"sundays?", r"søndag(?:e|en|ene)?"),
}
#: Times of day as words — the longer word first where one contains another.
TIME_WORDS: tuple[tuple[str, tuple[int, int]], ...] = (
    (r"afternoons?|eftermiddag(?:en|e|s)?", (14, 0)),
    (r"mornings?|morgen(?:en|er|s)?", (8, 0)),
    (r"noon|midday|middag(?:en|s)?", (12, 0)),
    (r"evenings?|aften(?:en|er|s)?", (19, 0)),
    (r"nights?|nightly|nat|natten", (2, 0)),
)
#: Words that change what the rest means — asked back, never read past.
ASK_BACK_WORDS = frozenset("""
except excluding but not never without apart besides unless until till before after from between
starting since next last first third fourth fifth other second alternate alternating fortnight
fortnightly biweekly undtagen ikke aldrig uden bortset medmindre indtil før fra mellem siden næste
sidste første tredje fjerde femte anden andet
""".split())
#: A day relative to now, not a recurrence ("i morgen" is tomorrow, not "in the morning").
_RELATIVE = re.compile(r"\b(?:i\s+(?:morgen|overmorgen|dag|aften|nat|går)|tomorrow|today|tonight|"
                       r"this\s+(?:morning|afternoon|evening|week|weekend|month))\b")
#: A skip: "every other Monday" is not "every Monday".
_SKIP = re.compile(r"\b(?:every|each)\s+(?:other|second|third|alternate)\b|"
                   r"\bhver(?:t)?\s+(?:anden|andet|tredje)\b|\b(?:fortnightly|biweekly|bi-weekly)\b")
_TOKEN = re.compile(r"[^\W_]+(?:[.:][0-9]+)?", re.UNICODE)
WEEKDAYS_WORDS = r"weekdays?|hverdag\w*"
WEEKEND_WORDS = r"weekends?|weekender|weekenden"
DAILY_WORDS = (r"every\s+day|each\s+day|daily|hver\s+dag|dagligt?|alle\s+dage|nightly|"
               r"(?:every|each)\s+(?:morning|afternoon|evening|night)|"
               r"hver\s+(?:morgen|eftermiddag|aften|nat)")
WEEKLY_WORDS = r"every\s+week|each\s+week|weekly|hver\s+uge|ugentligt?"
MONTHLY_WORDS = r"every\s+month|each\s+month|monthly|hver\s+måned|månedligt?"
HOURLY_WORDS = r"every\s+hour|each\s+hour|hourly|hver\s+time"
#: A count per week without the days: the days are what is missing.
PER_WEEK_WORDS = (r"(?:twice|two\s+times|three\s+times|\d+\s+times)\s+(?:a|per|each)\s+week|"
                  r"(?:to|tre|fire|\d+)\s+gange\s+(?:om|i|per|hver)\s+ugen?|some\s+days|nogle\s+dage")
#: Words that ask for a recurrence without saying how often.
VAGUE_WORDS = (r"sometimes|often|regularly|now\s+and\s+then|occasionally|every|each|"
               r"nogle\s+gange|tit|jævnligt|af\s+og\s+til|hver|hvert")
_UNITS = {"s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1, "sekund": 1, "sekunder": 1,
          "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60, "minut": 60, "minutter": 60,
          "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600, "t": 3600, "time": 3600,
          "timer": 3600}
_INTERVAL = re.compile(r"\b(?:every|each|hvert?)\s+(\d+)\.?\s*(seconds?|secs?|sekund(?:er)?|s|"
                       r"minutes?|mins?|minut(?:ter)?|m|hours?|hrs?|h|time[r]?|t)\b")
_AT = re.compile(r"\b(?:at|kl\.?|klokken)\s*(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?\b")
_AMPM = re.compile(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)\b")
_CLOCK = re.compile(r"\b(\d{1,2}):(\d{2})\b")
_DOM = re.compile(r"\b(?:on\s+)?the\s+(\d{1,2})(?:st|nd|rd|th)\b|\bden\s+(\d{1,2})\.")


@dataclass(frozen=True)
class Rhythm:
    kind: str                         # "interval" | "daily" | "weekly" | "monthly"
    every_seconds: int = 0            # interval only (≥ 60)
    weekdays: tuple[int, ...] = ()    # 0 = Monday … 6 = Sunday
    day_of_month: int = 0
    at: tuple[int, int] = DEFAULT_AT  # local hour, minute
    tz: str = "UTC"                   # IANA name
    assumed: tuple[str, ...] = ()     # what the words did not say, e.g. ("time of day: 08:00",)
    words: str = ""

    def describe(self) -> str:
        """"Mondays at 08:00 (Europe/Copenhagen) — you did not say a time; 08:00 assumed"."""
        hm = f"{self.at[0]:02d}:{self.at[1]:02d}"
        if self.kind == "interval":
            s = self.every_seconds
            if s % 3600 == 0:
                base = "Every hour" if s == 3600 else f"Every {s // 3600} hours"
            else:
                base = "Every minute" if s == 60 else f"Every {s // 60} minutes"
        elif self.kind == "daily":
            base = f"Every day at {hm} ({self.tz})"
        elif self.kind == "monthly":
            base = f"On day {self.day_of_month} of every month at {hm} ({self.tz})"
        else:
            base = f"{_days(self.weekdays)} at {hm} ({self.tz})"
        said = [_ASSUMED_WORDS.get(a.split(":", 1)[0], a).format(v=a.split(":", 1)[-1].strip())
                for a in self.assumed]
        return base + (" — " + "; ".join(said) if said else "")

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @staticmethod
    def from_json(s: str) -> "Rhythm":
        d = json.loads(s)
        return Rhythm(kind=str(d["kind"]), every_seconds=int(d.get("every_seconds") or 0),
                      weekdays=tuple(int(x) for x in d.get("weekdays") or ()),
                      day_of_month=int(d.get("day_of_month") or 0),
                      at=tuple(int(x) for x in d.get("at") or DEFAULT_AT),        # type: ignore[arg-type]
                      tz=str(d.get("tz") or "UTC"),
                      assumed=tuple(str(x) for x in d.get("assumed") or ()),
                      words=str(d.get("words") or ""))


_ASSUMED_WORDS = {
    "time of day": "you did not say a time; {v} assumed",
    "am/pm": "you did not say am or pm; {v} assumed",
    "day": "you did not say a day; {v} assumed",
    "day of month": "you did not say a day of the month; the {v} assumed",
}


def _days(days: tuple[int, ...]) -> str:
    if days == (0, 1, 2, 3, 4):
        return "Weekdays"
    if days == (5, 6):
        return "Weekends"
    names = [DAY_NAMES[d] + "s" for d in days]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _ordinal(n: int) -> str:
    suffix = "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


@dataclass(frozen=True)
class Unparsed:
    words: str
    missing: str                      # "which days" | "how often" | "the words were not understood"


class _Reader:
    """The words, and which characters a pattern has READ — whatever is left must be harmless."""

    def __init__(self, text: str):
        self.text = text
        self.read: list[tuple[int, int]] = []

    def find(self, pattern: str | re.Pattern):
        rx = pattern if isinstance(pattern, re.Pattern) else re.compile(rf"\b(?:{pattern})\b")
        m = rx.search(self.text)
        if m:
            self.read.append(m.span())
        return m

    def find_all(self, pattern: str) -> list:
        ms = list(re.finditer(rf"\b(?:{pattern})\b", self.text))
        self.read += [m.span() for m in ms]
        return ms

    def unread(self) -> list[str]:
        out = []
        for m in _TOKEN.finditer(self.text):
            if not any(a <= m.start() and m.end() <= b for a, b in self.read):
                out.append(m.group(0))
        return out


def _ask_back(r: _Reader) -> str | None:
    """The first word left unread that changes what the rest means (or a number nothing read)."""
    for tok in r.unread():
        if tok in ASK_BACK_WORDS or any(c.isdigit() for c in tok):
            return tok
    return None


def _time_of(r: _Reader) -> tuple[tuple[int, int] | None, list[str], bool]:
    """(the time the words say, what was assumed about it, whether the time was invalid)."""
    for rx, english in ((_AT, True), (_AMPM, False)):
        m = r.find(rx)
        if m:
            h, mi, ampm = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "")
            if ampm and not 1 <= h <= 12:
                return None, [], True
            if ampm == "pm" and h < 12:
                h += 12
            elif ampm == "am" and h == 12:
                h = 0
            if not (0 <= h <= 23 and 0 <= mi <= 59):
                return None, [], True
            said_at = english and m.group(0).startswith("at")
            if said_at and not ampm and 1 <= h <= 12 and not m.group(1).startswith("0"):
                return (h, mi), [f"am/pm: {h:02d}:{mi:02d}"], False  # "at 7" — 07:00, said out loud
            return (h, mi), [], False
    m = r.find(_CLOCK)
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
        if not (0 <= h <= 23 and 0 <= mi <= 59):
            return None, [], True
        if 1 <= h <= 12 and not m.group(1).startswith("0"):
            return (h, mi), [f"am/pm: {h:02d}:{mi:02d}"], False
        return (h, mi), [], False
    for words, hm in TIME_WORDS:
        if r.find(words):
            return hm, [], False
    return None, [], False


def parse_rhythm(words: str, *, tz: str) -> Rhythm | Unparsed:
    """What `words` say about when — or what they leave out, or what they would need to mean.
    Never guesses a frequency, and never reads past a word that changes what the rest means."""
    text = " ".join((words or "").lower().split())
    for rx in (_RELATIVE, _SKIP):
        m = rx.search(text)
        if m:
            return Unparsed(words, f"what '{m.group(0)}' means here")
    r = _Reader(text)
    at, assumed, invalid_time = _time_of(r)
    if invalid_time:
        return Unparsed(words, "a valid time of day")

    m = r.find(_INTERVAL)
    if m:
        seconds = int(m.group(1)) * _UNITS.get(m.group(2), 0)
        if seconds < MIN_INTERVAL:
            return Unparsed(words, "how often")
        result: Rhythm | Unparsed = Rhythm(kind="interval", every_seconds=seconds, tz=tz, words=words)
    elif r.find(HOURLY_WORDS):
        result = Rhythm(kind="interval", every_seconds=3600, tz=tz, words=words)
    elif r.find(PER_WEEK_WORDS):
        result = Unparsed(words, "which days")
    else:
        if at is None:
            at = DEFAULT_AT
            assumed.append(f"time of day: {at[0]:02d}:{at[1]:02d}")
        days = tuple(sorted(d for d, forms in WEEKDAY_WORDS.items() if r.find_all("|".join(forms))))
        daily = r.find(DAILY_WORDS)
        if days:
            result = Rhythm(kind="weekly", weekdays=days, at=at, tz=tz, assumed=tuple(assumed), words=words)
        elif r.find(WEEKDAYS_WORDS):
            result = Rhythm(kind="weekly", weekdays=(0, 1, 2, 3, 4), at=at, tz=tz,
                            assumed=tuple(assumed), words=words)
        elif r.find(WEEKEND_WORDS):
            result = Rhythm(kind="weekly", weekdays=(5, 6), at=at, tz=tz, assumed=tuple(assumed),
                            words=words)
        elif r.find(WEEKLY_WORDS):
            result = Rhythm(kind="weekly", weekdays=(0,), at=at, tz=tz,
                            assumed=tuple(assumed + ["day: Monday"]), words=words)
        elif r.find(MONTHLY_WORDS):
            dm = r.find(_DOM)
            dom = int(dm.group(1) or dm.group(2)) if dm else 1
            if not 1 <= dom <= 28:
                return Unparsed(words, "which days")
            extra = [] if dm else [f"day of month: {_ordinal(1)}"]
            result = Rhythm(kind="monthly", day_of_month=dom, at=at, tz=tz,
                            assumed=tuple(assumed + extra), words=words)
        elif daily:
            result = Rhythm(kind="daily", at=at, tz=tz, assumed=tuple(assumed), words=words)
        elif not any(a.startswith("time of day") for a in assumed) or re.search(
                rf"\b(?:{VAGUE_WORDS})\b", text):
            result = Unparsed(words, "how often")        # a time was said, or "every"/"sometimes"
        else:
            result = Unparsed(words, "the words were not understood")
    odd = _ask_back(r)
    if odd is not None:
        return Unparsed(words, f"what '{odd}' means here")
    return result


def _zone(tz: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _matches(r: Rhythm, d: date) -> bool:
    if r.kind == "daily":
        return True
    if r.kind == "weekly":
        return d.weekday() in r.weekdays
    if r.kind == "monthly":
        return d.day == r.day_of_month
    return False


def next_fire(r: Rhythm, after: float) -> float:
    """The first fire strictly after `after` (epoch seconds), at local wall-clock time in `r.tz` —
    so across a daylight-saving switch Monday 08:00 is still 08:00 where the person is."""
    if r.kind == "interval":
        return after + max(MIN_INTERVAL, r.every_seconds)
    zone = _zone(r.tz)
    day = datetime.fromtimestamp(after, zone).date()
    for _ in range(400):
        if _matches(r, day):
            candidate = datetime(day.year, day.month, day.day, r.at[0], r.at[1], tzinfo=zone)
            ts = candidate.timestamp()
            if ts > after:
                return ts
        day += timedelta(days=1)
    return after + 86400.0          # unreachable for a valid rhythm; never a tight loop


def next_fires(r: Rhythm, after: float, n: int = 3) -> list[float]:
    out, t = [], after
    for _ in range(n):
        t = next_fire(r, t)
        out.append(t)
    return out


def local_time(ts: float, tz: str) -> str:
    """"Mon 2026-09-28 08:00 CEST" — a fire as the person reads it."""
    return datetime.fromtimestamp(ts, _zone(tz)).strftime("%a %Y-%m-%d %H:%M %Z")


def local_tz() -> str:
    """The server's own time zone, as an IANA name: TZ, else the /etc/localtime link, else UTC."""
    env = (os.environ.get("TZ") or "").strip().lstrip(":")
    if env:
        try:
            ZoneInfo(env)
            return env
        except (ZoneInfoNotFoundError, ValueError):
            pass
    try:
        target = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in target:
            name = target.split("zoneinfo/", 1)[1]
            ZoneInfo(name)
            return name
    except (OSError, ZoneInfoNotFoundError, ValueError):
        pass
    return "UTC"
