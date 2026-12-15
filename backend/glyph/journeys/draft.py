"""Write an exploration down, so a second run can replay it.

The recorder can only compare two runs of the SAME flow (`_observe_core`, server.py), which is why
it needs a declared journey and why free exploration cannot be recorded directly: an exploration
takes a different path every time. But an exploration that is WRITTEN DOWN stops being free — the
draft is a fixed script, and every run after the first is a replay. That is the whole idea here.

The recovery this rests on is mechanical, not a guess. A recorded click is
`{"action": "click", "element_index": 7}`, and an index cannot be replayed: `_extract_elements`
re-derives indices from whatever is visible (browser.py:526), so the list shifts with the page. But
the read or navigate before it carries `elements: [{index, role, name}]`, and index 7 in THAT list
is the visible name — which is exactly what `run_journey` matches a step's target on
(run.py:146-147). So the name is read out of the recording; nothing is inferred.

A name is only a handle if it identifies ONE element, though, and on a real page it often does not:
164 of the 225 element lists in the live database repeat a visible name. `run_journey` takes the
FIRST match, so a name shared with an earlier element addresses that earlier element — and this
module holds the whole frame, so it can see that before it emits the step. It is treated as an
unrecoverable name is treated, and for the same reason.

Pure: no database, no browser, no filesystem. `events` are `tool_events` rows (db.py:54) in the
order they happened, and the caller decides where — or whether — the YAML lands. That last part is
deliberate: a journey file goes into the user's checkout and is versioned with their code, and that
is a person's decision, not this module's.
"""
from __future__ import annotations

import json

from glyph.journeys.model import Journey, Step

__all__ = ["journey_from_events", "to_yaml"]

#: Everything else the browser can do — `screenshot`, `scroll`, `read` — is how the explorer LOOKED
#: at the page, not what it did to the product. `sign_in` is an action and still not a step; see
#: `_account_of`.
_DRIVING = ("click", "type")


def _loads(raw) -> dict:
    try:
        out = json.loads(raw or "{}")
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


def _one_line(reason, limit: int = 120) -> str:
    """A browser error, flattened to fit on one line of a problems list.

    Not cosmetic. Measured over session a1b646a4, a failed `goto` comes back carrying Playwright's
    own multi-line call log — `Page.goto: Download is starting\\nCall log:\\n  - navigating to
    "…"\\n` — and a problems list is rendered as one line per problem. Three of those in a row turn
    a list a person can scan into a wall they skip, and the whole value of this list is that it gets
    read.

    What it does NOT do is interpret: the status or message is passed through verbatim up to the
    cap, because the reason a page would not load is the caller's question, not this module's."""
    text = " ".join(str(reason if reason not in (None, "") else "failed").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _relative(url: str, base_url: str) -> str:
    """`url` as a path under `base_url`, or `url` untouched when it is somewhere else.

    Matched on a BOUNDARY rather than with a bare `startswith`, because a bare one is wrong in a way
    that replays silently: `http://localhost:3000` is a raw-string prefix of
    `http://localhost:30001/admin`, and `startswith` would emit `1/admin`, which `run_journey` joins
    back onto the base (run.py:135) as `http://localhost:3000/1/admin` — a different host's page,
    replayed without a word about it.

    What this does NOT normalise: a base and a URL that name the same server differently — a
    trailing-slash difference is handled, but `http://127.0.0.1:3000` against a base of
    `http://localhost:3000` stays absolute. That is the safe direction (an absolute target is passed
    through verbatim), and it means a draft can carry a hard-coded host the user may want to relax
    by hand."""
    base = (base_url or "").rstrip("/")
    if not base:
        return url
    if url == base:
        return "/"
    if url.startswith(base) and url[len(base):][:1] in ("/", "?", "#"):
        rest = url[len(base):]
        return rest if rest.startswith("/") else "/" + rest
    return url


def _account_of(args: dict) -> str:
    """A `sign_in` is not a step, and the reason is `_observe_one_pass`'s (server.py): signing in
    happens identically in both runs, so it is the journey's PRECONDITION rather than part of the
    flow — the recorder even discards its traffic before the flow's own is collected.

    It is not discarded HERE, though, because the format has a place for a precondition: `as:`,
    which is how `pick-a-client.yaml` declares the account it runs under. Dropping the name would
    make the draft unreplayable for the very journeys that most need one."""
    return str(args.get("account") or "").strip()


def journey_from_events(events, *, name, base_url="") -> tuple[Journey, list[str]]:
    """(journey, problems). `problems` are the recorded actions this could not turn into a step.

    A step whose element name cannot be recovered is NEVER guessed at, and in particular never falls
    back to the index. An index that happens to be right today gives a journey that breaks silently
    tomorrow — it clicks whatever has drifted into slot 7 and reports whatever that does — which is
    worse than a journey that refuses. A name that is recoverable but AMBIGUOUS — shared with an
    earlier element in the same frame — is refused on the same grounds and by the same machinery
    (`_name_at`): it is a guess dressed as a recovery, and the replay resolves it to the other
    element every time rather than occasionally.

    An unrecoverable step TRUNCATES the rest of the flow rather than being skipped. A journey is a
    sequence: step N+1 is performed wherever step N left the browser, so a step dropped from the
    middle does not cost one step, it aims every following step at a page the replay never reached.
    `run_journey` would then look for the next field on the previous page and report `unverifiable`
    — loudly, but blaming the wrong thing. The problems list says how much was dropped.

    NOT covered, deliberately: a click that causes a NAVIGATION leaves the tool's handles stale, and
    the next click's index then resolves — via `_click`'s retry path (browser.py:578-582) — against
    a freshly extracted list from the new page that appears in no result at all. The recording
    cannot distinguish that from an ordinary click, so a name recovered from the pre-click frame can
    be the wrong element's. Nothing here detects it; a draft is a proposal a person reads.
    """
    journey = Journey(name=str(name))
    problems: list[str] = []
    frame: list[dict] | None = None       # the element list the next index resolves against
    dropped = 0

    for i, raw in enumerate(events or []):
        if dropped:
            dropped += 1
            continue
        if (raw or {}).get("tool") != "browser":
            continue
        args, result = _loads(raw.get("args_json")), _loads(raw.get("result_json"))
        action = str(args.get("action") or "").strip().lower()
        where = f"event {i} ({action or 'no action'})"
        if not action:
            problems.append(f"{where}: could not be read as a browser call")
            continue

        # One rule for the frame, and it mirrors the tool exactly: `self._handles` is rebuilt
        # precisely when `_extract_elements` runs, and every result that carries an `elements` key
        # is a result that just ran it — `read`, a successful `navigate` (which ends in `_read`,
        # browser.py:394), `scroll` (which does too, line 424), and `_bad_index`, which re-extracts
        # so the model gets valid indices to retry with (line 558). A `_bad_index` list can be
        # empty; an empty frame is still a frame, and every index against it is then out of range,
        # which is the truth.
        if "elements" in result:
            frame = [e for e in result.get("elements") or [] if isinstance(e, dict)]
        elif action == "navigate" and not _ok(raw, result):
            # It moved the browser and produced no list: `_navigate` returns early on a >=400 status
            # (browser.py:387) before it ever calls `_read`, so the tool is left holding the
            # PREVIOUS page's detached handles. Keeping the old frame here would recover a name off
            # a page that is no longer on screen.
            frame = None

        if action == "sign_in":
            journey.account = _account_of(args) or journey.account
            continue
        if action in ("screenshot", "scroll", "read"):
            continue

        if action == "navigate":
            url = str(args.get("url") or "")
            if not _ok(raw, result):
                # Replayed, a failed navigation ends the whole journey as `unverifiable`
                # (run.py:138), so a journey containing one can never be green whatever the product
                # does. The explorer is told to try a URL that does not exist (usertest.py step 4),
                # so this is an expected part of a recording, not a malfunction.
                problems.append(f"{where}: {url or 'the url'} did not load "
                                f"({_one_line(result.get('status') or result.get('error'))}) — "
                                f"left out, and the element list is no longer trustworthy")
                continue
            journey.steps.append(Step(action="goto", target=_relative(str(result.get("url") or url),
                                                                     base_url)))
            continue

        if action not in _DRIVING:
            # A new primitive would otherwise vanish from the draft without a word. It does not
            # truncate: this cannot know whether the action drove the product or only looked at it,
            # and truncating on a `read`-like addition would throw away a good recording. What that
            # does NOT cover is a new DRIVING action, which would leave a hole in the flow — the
            # problem says so and a person reads it.
            problems.append(f"{where}: {action!r} is not one of "
                            f"{', '.join(('navigate', *_DRIVING))} — left out of the draft")
            continue

        if not _ok(raw, result):
            # The click did not happen, so the page did not change and the explorer carried on from
            # the same place — and `_bad_index` has already re-established the frame above. Skipping
            # it keeps the draft faithful to what actually occurred.
            problems.append(f"{where}: the {action} did not succeed — left out")
            continue

        target, why = _name_at(frame, args.get("element_index"))
        if why:
            problems.append(f"{where}: {why}")
            dropped = 1
            continue
        step = Step(action=action, target=target)
        if action == "type":
            step.text = str(args.get("text") or "")
        journey.steps.append(step)

    if dropped > 1:
        problems.append(f"{dropped - 1} further recorded action(s) after it were not translated: a "
                        f"journey is a sequence, and every one of them assumes the step above "
                        f"happened.")
    return journey, problems


def _ok(row: dict, result: dict) -> bool:
    """The row's own `ok` column when it has one, else the result's own flag.

    Both are consulted because they are written by different things: `ok` is the column the tool
    layer stamps, and `{"ok": ...}` is the browser's own answer inside `result_json`. A row missing
    the column entirely (an older recording) still has the result."""
    if row.get("ok") is not None:
        return bool(row["ok"]) and result.get("ok", True) is not False
    return result.get("ok", True) is not False


def _same_name(a, b) -> bool:
    """`run_journey`'s comparison, and deliberately not a second one.

    It matches `str(e["name"]).strip().lower()` against `step.target.strip().lower()`
    (run.py:150-151). A uniqueness test written with any other normalisation would disagree with the
    exact behaviour it exists to predict — a stricter one (`==`) calls `  DOWNLOAD ` and `Download`
    two elements and lets the ambiguous step through; a looser one refuses steps that would have
    replayed fine."""
    return str(a or "").strip().lower() == str(b or "").strip().lower()


def _name_at(frame, index) -> tuple[str, str]:
    """(name, "") or ("", why it cannot be recovered).

    Four ways it fails, and none of them may fall back to the index. The third is the quiet one: an
    element whose name is `""` — `_NAME_JS` (browser.py:99) has no text, aria-label, value,
    placeholder or title to offer, which is what an icon-only link looks like. Measured on session
    d9df949b, index 0 of every page of that site is `{'role': 'a', 'name': ''}`, the logo. Emitted
    as `click: ""`, `run_journey` would match the FIRST nameless element on whatever page it landed
    on, which is a different element on most of them.

    The fourth is quieter still, because the name IS recoverable and is simply not a handle. A name
    identifies an element only if it identifies ONE, and `run_journey` resolves a step by taking the
    first element whose name matches. Measured on session e6f96e08, `quaternius.com` lists seventeen
    elements of which two are named `Download` — the `a` at index 10 in the body and the `button` at
    index 15 in the dialog — and the explorer clicked 15. Emitted as `click: "Download"`, the replay
    clicks index 10 and the download never starts, which is worse than every failure above it: a
    step that cannot be recovered at least says so, while this one reports a confident RED for a
    defect the product does not have.

    A LATER duplicate only. If the recorded index is the first match, the replay resolves to that
    same element and the duplicate further down is never reached, so the step is safe and refusing
    it would truncate a flow that would have replayed correctly. Over every recording in the live
    database, 4 of the 36 recoverable-name actions sit on a page that repeats the name and 2 of
    those are the first match — refusing all four would throw away two good journeys, and each
    refusal costs the whole flow after it, not one step.

    Frame position, not the `index` FIELD, on both sides of the comparison — the same addressing
    `frame[index]` already uses two lines above. `_extract_elements` numbers what it emits with
    `"index": len(self._handles)` (browser.py:544) and `_handle_for` indexes that same list, so the
    two are equal by construction; using one of them throughout is what keeps this honest if they
    ever stop being."""
    if not isinstance(index, int) or isinstance(index, bool):
        return "", f"no element_index to recover a name from ({index!r})"
    if frame is None:
        return "", (f"element_index {index} has no element list before it — no read, navigate or "
                    f"scroll recorded the page it refers to")
    if index < 0 or index >= len(frame):
        return "", (f"element_index {index} is outside the {len(frame)} element(s) the page before "
                    f"it listed")
    name = str(frame[index].get("name") or "").strip()
    if not name:
        return "", (f"element_index {index} is a {frame[index].get('role') or 'element'} with no "
                    f"name — there is nothing for a replay to match on")
    first = next(i for i, e in enumerate(frame) if _same_name(e.get("name"), name))
    if first != index:
        shared = sum(1 for e in frame if _same_name(e.get("name"), name))
        return "", (f"element_index {index} is named {name!r} and so are {shared - 1} other "
                    f"element(s) on that page, the first at {first} — a replay matches the first "
                    f"one (run.py:146), so this step would drive a different element")
    return name, ""


def _scalar(value: str) -> str:
    """One YAML double-quoted scalar, always quoted.

    Always, because the alternative is a family of silent corruptions rather than a parse error.
    pyyaml resolves a bare `yes`, `no`, `on`, `off` and `~` to booleans and null, and a bare `100`
    to an int — and `model.py` coerces whatever it gets with `str(...)`, so `yes` arrives as the
    target `"True"`: a step that matches nothing, in a file that reports no problem. Leading `#`,
    `-`, `*`, `&` and `:` each break the document a different way, and a real page produces all of
    them.

    `json.dumps` is the escaper because a JSON string literal IS a valid YAML 1.1 double-quoted
    scalar — same delimiters, same backslash escapes, same `\\uXXXX` — and it is the one in the
    standard library that is exhaustively correct about control characters. `ensure_ascii=False`
    keeps `Fortæl os om dit projekt...` readable to the person reviewing the draft."""
    return json.dumps(str(value), ensure_ascii=False)


def to_yaml(journey) -> str:
    """The draft as a `.glyph/journeys/*.yaml` file — as a STRING.

    No path argument, and the module opens nothing: the file belongs in the user's checkout,
    versioned with the code it describes, and putting it there is a decision for a person.

    Emitted WHOLE, with no cap and no split. Measured over every browser-driving session in the
    live database (18 of them), the longest recording is 59 candidate steps and the real `usertest`
    session is 19 — the feared 200-step transcript does not occur. A cap would have to cut
    somewhere, and a cut in the middle of a form gives a journey that types a name and never
    submits, which is a worse artifact than a long one. The header instead reports the shape,
    because that is what the reviewer actually needs: 54 of that longest recording's 59 steps are
    bare `goto`s with nothing between them, which is a crawl rather than a flow, and it is obvious
    at a glance in the file. Splitting one recording into several journeys is a real option, but it
    is the caller's — this returns one journey because one recording is one flow."""
    gotos = sum(1 for s in journey.steps if s.action == "goto")
    lines = [
        "# Drafted from a recorded exploration — a PROPOSAL, not a measurement.",
        "#",
        "# Every target below was read out of the recording: the click said `element_index: N`, and",
        "# the read before it named element N. Nothing here was inferred, and a step whose name",
        "# could not be recovered was left out rather than guessed at.",
        "#",
        f"# {len(journey.steps)} step(s), {gotos} of them page visits. A long run of `goto`s with",
        "# nothing between them is a crawl, not a flow — those are the ones to delete first.",
        "#",
        "# Read it before you keep it: check the order is a flow a user would take, add the `expect:`",
        "# blocks that say what should happen, and delete the steps that were only the explorer",
        "# looking around.",
        f"name: {_scalar(journey.name)}",
    ]
    if journey.parts:
        lines.append("parts: [" + ", ".join(_scalar(p) for p in journey.parts) + "]")
    if journey.account:
        # The precondition, not a step — see `_account_of`.
        lines.append(f"as: {_scalar(journey.account)}")
    if journey.surface:
        lines.append(f"surface: {_scalar(journey.surface)}")
    if not journey.steps:
        # `steps: []`, never a bare `steps:`: the latter is null, and while `model.py` tolerates it
        # (`data.get("steps") or []`), an empty flow-sequence says "none" out loud to the person.
        lines.append("steps: []")
        return "\n".join(lines) + "\n"
    lines.append("steps:")
    for step in journey.steps:
        lines.append(f"  - {step.action}: {_scalar(step.target)}")
        if step.action == "type":
            # Written even when empty: `type` with no text clears a field, which is a real thing the
            # explorer did, and the key's absence would read as an omission rather than as a value.
            lines.append(f"    text: {_scalar(step.text)}")
    return "\n".join(lines) + "\n"
