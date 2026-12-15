"""What two runs of the same flow BOTH did — the only part of a recording safe to assert.

This is `journeys/carrier.py`'s mirror image. That module keeps what DIFFERS between two runs,
because a carrier is an identity and a value present in both is a constant. This one keeps what
STAYED THE SAME, because a request that happened once may have depended on timing, on data or on
what the tester happened to click, and a test generated from it fails for reasons the code did not
cause. Same discipline in both: one mechanical rule, an honest empty answer, no model.

Characterization, never correctness. A Fact says "this is what happened twice", and nothing here
decides whether it should have — `classify` reports only what the evidence itself settles.

Duck-typed on purpose, exactly as `carrier.find_carrier` is: the inputs are `tools.browser.Seen`
objects, but importing the browser tool into this layer would tie a pure comparison to Playwright.
Anything with the six fields read below works.

"Nothing was the same both times" and "nothing was observed" are opposite claims that both reduce
to an empty list, so this module does not return a list. `StableResult` is `CarrierResult`'s shape
and exists for `CarrierResult`'s reason: a pure answer that can say honestly why it is empty. An
earlier version returned `[]` for both and left the distinction to the caller, which meant the
pipeline as a whole did not keep it — a recording that did not happen is not an empty recording."""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from glyph.knowledge.integrations import canon_path
from glyph.observe.classify import ERROR_KINDS

__all__ = ["Fact", "StableResult", "stable_across", "url_pattern"]

#: How many distinct messages one fact carries. A page in a retry loop throws the same error with a
#: different id in it every time, and each of those is a distinct message; the fact is written whole
#: into a file a person opens. Which ones survive the cap is the sorted order, so it is at least the
#: same few in both runs rather than whichever arrived first.
MAX_MESSAGES = 5

#: A path segment that is a VALUE rather than a name: a row id, a uuid, a hash. Bare digits, the
#: canonical uuid layout, and long hex. Lowercase-only because `canon_path` has already lowercased.
#: Not covered: short mixed-case ids (`a7f3k`, base62 slugs) read as names, so two runs that create
#: two of those meet nowhere and their endpoint drops out of the stable list — the same direction
#: every other decision here fails in, saying less rather than asserting something wrong.
_ID_SEG = re.compile(
    r"^(?:\d+"
    r"|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|[0-9a-f]{16,})$"
)


@dataclass(frozen=True)
class Fact:
    """One behaviour observed identically in both runs.

    `seen_twice` is always True and is stored anyway, so that a fact read back out of a file says
    on its face why it was considered assertable. Nothing in this module can produce False.

    `resource_type` travels from the recorder untouched, and `classify` is the only thing that
    reads it: a 404 the app fired at itself and a 404 the tester navigated to are the same status,
    and this field is the whole of what separates them. It is part of the key below, so a fact that
    carries one is a fact whose two runs AGREED about who asked.

    `messages` is what a defect ACTUALLY SAID, and it exists because nothing else survives: the
    recorder keeps the text on its `Seen`, but only `Fact`s are persisted, so a message left behind
    here is gone the moment the recording is saved — and a defect on the human list that cannot say
    what the error was is close to useless to whoever reads it.

    It is in tension with everything else in this module and the tension is resolved one way: a
    message is a VALUE, this layer exists to strip values so two runs can meet, so the message is
    NOT part of the key. Only the messages BOTH runs produced under this key are carried, so
    nothing here asserts a string one run happened to print. Two runs that threw different errors
    on the same page still report the defect and simply claim no message — the alternative, keying
    on the text, makes a page that throws twice with different words look like a page that is fine.

    Still not covered: two different console errors on the same page are still ONE fact, because
    they are one key. It now names both of them instead of neither."""
    method: str
    url_pattern: str
    status: int
    body_shape: str
    kind: str = "response"
    seen_twice: bool = True
    #: Playwright's word for what issued the request — `document` for a navigation, `xhr`/`fetch`
    #: for the app itself. `""` for the error kinds and for anything recorded before this existed.
    resource_type: str = ""
    #: Sorted, capped, and empty unless the two runs said the same thing. A tuple rather than a
    #: list so a fact stays as immutable as the `frozen=True` above claims it is.
    messages: tuple[str, ...] = ()


@dataclass
class StableResult:
    """What two runs both did, and why that is empty when it is.

    `CarrierResult`'s shape, deliberately: same discipline, same failure mode to avoid. It is NOT
    iterable and has no `__len__` — a caller reaches through `.facts`, which is the point. A result
    that quacked like a list would let every existing caller keep treating it as one and never see
    the reason, which is the bug this replaced."""
    facts: list[Fact] = field(default_factory=list)
    reason: str = ""


def url_pattern(url: str) -> str:
    """The endpoint an observed URL belongs to.

    `canon_path` (knowledge/integrations.py) does the first half and is REUSED rather than
    re-derived, so an observed URL and a scanned HTTP seam land on the same key: it drops the
    scheme, host, query and fragment, collapses `//`, strips the trailing slash and lowercases.

    It does NOT do the half this module needs, despite the plan saying it does — read it: its
    `_PARAM_RE` collapses parameter DIALECTS in a written template (`{id}`, `:id`, `<int:id>`,
    `${jobId}`), which is what a code scanner is handed. A recording is handed the opposite thing,
    a URL the app really requested, where the id is a literal `4711`. So the segment pass below is
    the one rule this module adds, and it is applied after `canon_path`, not instead of it.

    Two runs create two different rows, so without it `/api/projects/4711` and `/api/projects/4712`
    are two endpoints and the interesting half of every recording falls out as unstable. The cost
    is that a numeric segment which is not an id — a year in `/reports/2024` — is generalised too;
    this rule cannot tell them apart and does not pretend to."""
    return "/".join("{}" if _ID_SEG.match(s) else s for s in canon_path(url).split("/"))


def _key(seen) -> tuple:
    """Everything that makes this the same behaviour, and nothing that makes it this occurrence.

    `at` and `text` are deliberately absent: a timestamp differs by construction, and a body's
    values are what `body_shape` was reduced from in the first place.

    `resource_type` IS here, for the same reason `method` is: one URL navigated to in one run and
    fetched by the app in the other is two behaviours, and merging them would have to publish one
    of the two resource types as the fact's own — a claim about a run that did not do that. The
    cost is that a URL requested differently in the two runs drops out as unstable, which is the
    direction every other decision in this module fails in."""
    return (seen.kind, str(seen.method or "").upper(), url_pattern(seen.url),
            int(seen.status), seen.body_shape, str(seen.resource_type or ""))


def _messages(run) -> dict[tuple, set[str]]:
    """The error text each key produced in one run.

    Only the kinds `classify` calls errors, which is the whole discrimination: for those, `text` is
    a message a person needs; for a response it is the BODY, whose values `body_shape` was reduced
    from in the first place. Carrying it for every kind is the one-line way to write this and it
    puts an id, a timestamp and a token straight back into the fact."""
    out: dict[tuple, set[str]] = defaultdict(set)
    for s in run:
        if s.kind in ERROR_KINDS and str(getattr(s, "text", "") or "").strip():
            out[_key(s)].add(str(s.text))
    return out


def stable_across(run_a, run_b) -> StableResult:
    """The facts both runs produced, in a stable order — and, when there are none, which kind of
    none it is.

    Set intersection, so a request repeated eight times in one run and twice in the other is one
    fact rather than eight — a poll would otherwise bury everything else in the list. The order is
    the sorted key, not the order anything was observed in: two recordings of one flow arrive in
    whatever order the network delivered them, and a stored list that reshuffles itself between
    runs is a diff nobody can read.

    Silence and disagreement are the two empties, exactly as in `find_carrier`, which refuses to
    report a talkative stack as mute. A run that produced no output at all did not observe the app
    being quiet — it did not observe. Two runs that both spoke and shared nothing DID observe, and
    the answer "nothing here is safe to assert" is a real finding about a flow that behaves
    differently every time.

    Neither reason names run A or run B: the question is symmetric, `stable_across(a, b)` and
    `stable_across(b, a)` are the same answer, and a reason that said "the first run" would make
    two equal results compare unequal."""
    if not run_a and not run_b:
        return StableResult(reason="neither run produced any output at all, so nothing was "
                                   "observed — this is not a recording of an app that is silent")
    if not run_a or not run_b:
        return StableResult(reason="one of the two runs produced no output at all, so nothing was "
                                   "observed — this is not a recording of an app that is silent")
    both = {_key(s) for s in run_a} & {_key(s) for s in run_b}
    if not both:
        return StableResult(reason="both runs were observed and had no behaviour in common, so "
                                   "nothing either of them did is safe to assert")
    said_a, said_b = _messages(run_a), _messages(run_b)
    facts = []
    for key in sorted(both, key=lambda k: (k[2], k[1], k[0], k[3], k[4], k[5])):
        kind, method, path, status, shape, issuer = key
        # Intersected, so a message only one run printed is never asserted — the same rule the key
        # above obeys, applied to the one value this module does carry.
        said = sorted(said_a.get(key, set()) & said_b.get(key, set()))[:MAX_MESSAGES]
        facts.append(Fact(method=method, url_pattern=path, status=status, body_shape=shape,
                          kind=kind, resource_type=issuer, messages=tuple(said)))
    return StableResult(facts, reason=f"{len(facts)} behaviours happened in both runs")
