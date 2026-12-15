"""Which recorded facts a human has to read, decided by EVIDENCE and never by judgment.

Nothing here asks whether behaviour is correct. That question has no mechanical answer at this
layer, and a model asked it produces a confident verdict with nothing behind it — this repository
has paid for that more than once. What is left is the small set of cases the evidence itself
settles:

- A 5xx and an uncaught script error are never what a product intended. Nobody ships a plan to
  return 500. Recording one as a characterization test would enshrine an outage as the contract.
- A 4xx the APP asked for is the app requesting something it does not have. That is not proof of a
  defect — a 401 before sign-in and a 404 behind a feature flag are both ordinary — but it is
  evidence enough to be worth one person's eye.
- Everything else carries no verdict at all. "This is what happens today" is the whole claim, and
  it is what makes the big list bulk-acceptable: accepting it requires deciding nothing.

- And some things cannot be judged from HERE at all. A development environment whose database is a
  copy of production, minus the gigabytes of images and video, legitimately 404s on a file that
  exists in production. The same 404 is a real defect there and an artifact here, and no recording
  can tell them apart. Those are `UNVERIFIABLE`: neither a pass nor a failure, the third state
  `journeys/run.py` uses for a journey it could not check and `improve/sources.py` uses for a
  scanner that never answered. They are COUNTED and shown, never dropped — an absent finding
  reading as a clean bill of health is the defect this whole design exists to prevent.

  This one is not a theory. On the feature's first real run eight of nine findings were missing
  logo files the product's owner already knew about, and eight-in-nine noise is what gets a feature
  switched off within a week.

The answers are strings because they are stored and compared as strings downstream. A fact this
table does not recognise falls to `CHARACTERIZATION` rather than to a verdict — being unfamiliar is
not evidence of anything."""
from __future__ import annotations

__all__ = ["classify", "DEFECT", "SUSPICIOUS", "CHARACTERIZATION", "UNVERIFIABLE",
           "ERROR_KINDS"]

DEFECT = "defect"
SUSPICIOUS = "suspicious"
CHARACTERIZATION = "characterization"
UNVERIFIABLE = "unverifiable"

#: The two recorder kinds that ARE an error. Deliberately a membership test rather than
#: `kind != "response"`: the short form convicts on no evidence, and the next kind the recorder
#: learns to emit would arrive already guilty.
#:
#: Public because `stable.py` reads it too, to decide whose `text` is a MESSAGE rather than a
#: response body. That is the same question asked twice — a kind whose text is an error message is
#: an error kind — and a second private copy of this tuple somewhere else is a thing that drifts.
ERROR_KINDS = ("console-error", "page-error")

#: The resource types that mean "a person put the browser here": Playwright calls a navigation's
#: own request a `document`, whether it was typed, clicked or redirected to. A membership test for
#: the mirror of the reason above — `resource_type != "xhr"` is the short way to write this clause,
#: and it would excuse the 404 of every image, stylesheet and font the app itself asked for.
#:
#: Not covered: a sub-frame's document is a `document` too, so an iframe the app embeds and that
#: 404s reads as a navigation. Telling the two apart needs the request's frame, which is not
#: recorded; this is the one case where the rule fails towards saying less.
_NAVIGATION_TYPES = ("document",)

#: Extensions whose absence a partial data copy explains: pictures, video, audio, After Effects
#: projects. These are CONTENT — rows in a database point at them, and a dev copy can legitimately
#: lack them while production has them.
#:
#: Deliberately NOT every static file, and the line is the whole care in this rule. A `.js` bundle,
#: a `.css` sheet and a `.woff2` font SHIP WITH THE CODE, so a 404 on one of those is a broken
#: deployment wherever you find it — excusing all static assets would have swallowed exactly the
#: kind of finding this feature is for. When in doubt a file belongs OUT of this tuple: the cost of
#: omitting one is a person reading a line they recognise, and the cost of including one is a real
#: defect that never gets mentioned.
_DATA_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".avif", ".bmp", ".ico",
                    ".mp4", ".mov", ".webm", ".m4v", ".mp3", ".wav", ".aep", ".aepx")

#: A path segment that is the STRING form of nothing. A URL built by interpolating a null field
#: produces one, and the request should never have been sent — so this is a defect about the
#: request, not about what is on disk, and no data copy however complete would make it correct.
#: Measured in the product that produced it: `/companies/${e.id}/${encodeURI(e.image)}` yields
#: "null" whenever a company has no image.
_EMPTY_NAMES = ("null", "undefined", "nan", "none", "")

#: The console message a browser emits for a subresource that 404d. It is the SAME missing file the
#: response fact already carries, counted a second time — so it inherits the response's fate rather
#: than convicting on its own. Any other message is the app's own code failing and stays a defect.
_LOAD_FAILURE = "failed to load resource"


def _last_segment(url: str) -> str:
    return (url or "").rstrip("/").rsplit("/", 1)[-1].split("?", 1)[0].lower()


def _is_missing_data_file(url: str) -> bool:
    return _last_segment(url).endswith(_DATA_EXTENSIONS)


def _is_the_string_form_of_nothing(url: str) -> bool:
    seg = _last_segment(url)
    stem = seg.rsplit(".", 1)[0] if "." in seg else seg
    return stem in _EMPTY_NAMES


def classify(fact) -> str:
    """`DEFECT`, `SUSPICIOUS`, `CHARACTERIZATION` or `UNVERIFIABLE` for one observed fact.

    Who issued the request is read off the fact, because it is EVIDENCE and the recorder observed
    it: Playwright's `resource_type` says `document` for a navigation and `xhr`/`fetch` for the app
    asking for something itself. That separates "the app asked for something it does not have" from
    "the user test opened a URL that does not exist ON PURPOSE" — the second is the app behaving
    correctly, and counting it fills the short list with exactly the noise that gets a feature
    switched off within a week.

    This used to be a `app_requested: bool = True` keyword, and nothing ever supplied it: a default
    no caller overrides is indistinguishable from a constant, so every recorded 4xx was suspicious
    and the distinction existed only in the docstring.

    A fact that does not say who asked — an old recording, a request that would not answer — stays
    SUSPICIOUS. The failure direction of "unknown" is a human reading one extra line, never a real
    404 going unmentioned. And none of this excuses a 5xx or a script error: those are the app's
    behaviour whoever put the browser there."""
    url = str(getattr(fact, "url_pattern", "") or "")
    kind = getattr(fact, "kind", "response")

    # FIRST, and the order is the point: a name that is the string form of nothing is a defect even
    # when its extension would otherwise excuse it. `null.png` is both a picture and a bug, and if
    # the data-file rule ran first the bug that produced it would never be mentioned.
    if kind not in ERROR_KINDS and _is_the_string_form_of_nothing(url):
        return DEFECT

    if kind in ERROR_KINDS:
        messages = tuple(getattr(fact, "messages", ()) or ())
        # Only when EVERY message is a subresource load failure. A mixed message must not be
        # excused by its softest line — an app whose code also threw is an app with a defect.
        if messages and all(_LOAD_FAILURE in str(m).lower() for m in messages):
            return UNVERIFIABLE
        return DEFECT

    status = int(getattr(fact, "status", 0) or 0)
    # A 500 is never explained by an absent file: a server that errors while serving something it
    # does not have is broken in a way a complete data copy would not fix.
    if status >= 500:
        return DEFECT
    if 400 <= status < 500:
        issued_by = str(getattr(fact, "resource_type", "") or "")
        if issued_by in _NAVIGATION_TYPES:
            return CHARACTERIZATION
        if _is_missing_data_file(url):
            return UNVERIFIABLE
        return SUSPICIOUS
    return CHARACTERIZATION
