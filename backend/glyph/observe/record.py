"""The two lists a recording produces, and the file it is kept in.

The split exists so that the list a human actually reads stays short. Accepting a characterization
test requires deciding nothing — it says "this is what happens today" and pins it — so the big list
is bulk-acceptable. The short one holds only what `classify` could settle on evidence: a 5xx, a
script error, a 4xx the app fired at itself. Neither list is a verdict on whether the product is
right; nothing in this package answers that question.

Storage follows `improve/sweeps.py`'s `SweepStore`: one JSON file per project subtree, written whole,
and unreadable content read back as "nothing" rather than raised — a half-written file must not take
down the run that was only comparing against it.

A recording holds the repository it was driven against as well as the facts (`part_of`). The board
of observed findings is rebuilt from EVERY recording at once, so a part known only to the run doing
the rebuilding gets stamped on every other flow's findings too — and the part is which checkout a
fix is branched, edited, built and gated in.

The rule this module exists to enforce, and the one thing here that is not bookkeeping: an empty
recording is never written. `journeys/report.should_write` and `scan.ScanRun.failed` are the same
rule in their own layers — a run that observed nothing and a run whose observation failed produce
the identical empty list, so this layer refuses to let either erase what a run that DID observe
something left behind. `save` reports the refusal rather than swallowing it, so a caller can say
"observed nothing" instead of "recorded", and it reports WHICH empty it was by passing on the
`StableResult`'s own reason — nothing here reconstructs that, because nothing here can see it. The
cost is that a recording
cannot be emptied through this store at all; deleting the file is the way, exactly as deleting
improve/ is the only way to un-sweep."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from glyph.observe.classify import CHARACTERIZATION, UNVERIFIABLE, classify
from glyph.observe.stable import Fact

__all__ = ["RecordingStore", "Saved", "lists"]


@dataclass
class Saved:
    """Whether a recording was written, and why not when it was not.

    `__bool__` is not decoration. This used to be a plain `bool`, and every object is truthy by
    default — so growing it into something that can carry a reason without this would turn
    `if not store.save(...)` into a branch that can never fire, and a refusal reading as a success
    is the precise failure this store exists to prevent."""
    written: bool
    reason: str = ""

    def __bool__(self) -> bool:
        return self.written

#: A recording's name is a flow's name — it comes from a person or a plan, never from this code, and
#: it becomes a filename. Anything with a separator or a dot-segment in it would write outside the
#: project directory, so the name is restricted to one plain slug rather than sanitised: silently
#: rewriting a name would make two flows share a file, which is the other half of the same bug.
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def lists(facts) -> dict[str, list[Fact]]:
    """`{"tests": [...], "attention": [...], "unverifiable": [...]}`.

    Three lists, and the third is not a tidier place to put inconvenient findings. `unverifiable`
    holds what could not be judged FROM HERE — a picture missing from a development copy of a
    production database is an artifact here and a real defect in production, and nothing in a
    recording separates them. It is counted and shown rather than dropped, because an absent finding
    reading as a clean bill of health is the failure this package exists to prevent.

    The split is `classify`'s answer and nothing else. Reading the status here instead would file a
    console error (status 0) as a test to pin, which is precisely what the two lists exist to stop.

    Who issued each request rides on the `Fact` itself, so nothing here has to be told: a 4xx the
    tester navigated to is on the big list and a 4xx the app fired at itself is on the short one.
    A fact whose `resource_type` is empty — an old recording, or a request that would not say — is
    still read as the app's, which costs a person one extra line rather than dropping a real 404."""
    out: dict[str, list[Fact]] = {"tests": [], "attention": [], "unverifiable": []}
    buckets = {CHARACTERIZATION: "tests", UNVERIFIABLE: "unverifiable"}
    for f in facts or []:
        out[buckets.get(classify(f), "attention")].append(f)
    return out


class RecordingStore:
    """Per-project recordings, one JSON file per flow under `<project_dir>/observe/`."""

    def __init__(self, project_dir: str):
        self.dir = Path(project_dir) / "observe"

    def path_for(self, name: str) -> Path:
        if not _NAME.match(name or ""):
            raise ValueError(f"a recording name must be a plain slug, not {name!r}")
        return self.dir / f"{name}.json"

    def names(self) -> list[str]:
        """Every flow this project has a recording FILE for, in name order.

        The board of observed findings is a projection of these files (server.py, `_observe_core`),
        and a recording is made one journey at a time — so a caller that files only the journey it
        just drove deletes every other journey's findings, `replace_audit_kind` replacing the whole
        kind. Reading them back is how the other journeys keep saying what they observed.

        Order is the sorted name and not the filesystem's. `glob` hands back the directory's own
        order, which on this machine is a hash of the name (measured: `middle, zebra, alpha`) — a
        stable order that means nothing to a reader and shifts as files come and go. The board is
        built by walking this list, so this is the order a person reads the cards in.

        A name that `path_for` would refuse is skipped rather than raised on: the directory is a
        place a person can drop a file, `load` refuses the names `path_for` refuses, and a listing
        that yielded one would hand its own caller a `ValueError` — an HTTP 500 out of the recorder
        after two full browser runs have been paid for, with every other recording left unread. The
        check is a match against the same pattern rather than a look for a separator because `glob`
        does not hide dotfiles (measured).

        What this does NOT check is whether the file holds a readable recording — `load` answers
        that, and answers it the same way for a corrupt file as for a flow that recorded nothing.
        The `OSError` guard below has NOT been observed to fire: `Path.glob` was measured to swallow
        every filesystem error it was written for — a missing directory, a plain file where the
        directory should be, and a directory with no permissions all return `[]` rather than raise.
        It is kept as a belt for an implementation that lists the directory itself, and no test
        covers it, because none can reach it."""
        try:
            stems = sorted(p.stem for p in self.dir.glob("*.json"))
        except OSError:
            return []
        return [s for s in stems if _NAME.match(s)]

    def load(self, name: str) -> list[Fact]:
        """The facts of a previous recording, or an empty list when there is no readable one.

        Empty here means "nothing to compare against", never "the flow does nothing" — see the
        module docstring for why that ambiguity is the reason `save` refuses an empty list."""
        raw = self._read(name).get("facts")
        if not isinstance(raw, list):
            return []
        return [f for f in (_parse_fact(r) for r in raw) if f is not None]

    def part_of(self, name: str) -> str:
        """Which repository this flow was recorded against, or "" when the recording does not say.

        The part decides the checkout a fix is branched, edited, built and gated in, and the board
        is rebuilt from EVERY recording — so a part held by the RUN instead of by the recording is
        stamped on every other flow's findings the moment one flow is re-recorded, moving the app's
        500 into the api's repository where the fix then edits code that cannot contain the defect.
        The recording is the only thing that knows which surface drove it, so it is what remembers.

        "" is a real answer and not a failure: a file written before this was stored says nothing,
        and the caller falls back to what it can infer about the PROJECT — a guess made here from
        whatever run is asking would be the same bug one layer down. A part that is not a string is
        also "" — the recording is a file a person can edit, and a list reaching `Proposal.part`
        and then `_root_for` is a crash inside the shift instead of a loud refusal."""
        part = self._read(name).get("part")
        return part.strip() if isinstance(part, str) else ""

    def _read(self, name: str) -> dict:
        """The stored object, or `{}` for anything that is not a readable one.

        Same answer as `SweepStore.load` for a half-written or hand-edited file: a crash here would
        take down a run that was only trying to compare against it. The name is still validated —
        `path_for` raises — because a name that would read outside the project is a caller bug, not
        a file that happens to be unreadable."""
        path = self.path_for(name)
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def save(self, name: str, facts, *, part: str = "") -> Saved:
        """Write `facts` as this flow's recording — a list, or the `StableResult` that produced it.

        `part` is which repository the surface this flow was driven against is served from, and it
        is written WITH the facts because it is a property of the recording rather than of whoever
        reads it back. It is refreshed on every write, so correcting a surface's repository and
        recording again corrects the recording; a refused write changes neither, which is the same
        rule as for the facts and for the same reason. See `part_of` for what "" means.

        `Saved.written` is True when it was written and False when it was refused for being empty,
        and it is refused whether or not a recording already exists, since an empty file on disk
        claims a run happened and saw nothing.

        `Saved.reason` is where the refusal says WHICH empty it was, and it is the result's own
        reason rather than a second one invented here: a run that produced no output did not
        observe, two runs that shared nothing did. This layer cannot tell those apart and does not
        try — it passes on what the layer that could see the difference said. A bare list arrives
        having forgotten, and gets the only honest reason left.

        Refusing EMPTINESS is the whole rule: refusing to overwrite would freeze the recording at
        whatever the first run happened to see, and the app changing is the thing being watched
        for.

        `facts` is materialised before it is measured, because `not <generator>` is False for every
        generator and a filtered result — `save(name, (f for f in facts if ...))`, the shape `lists`
        already accepts — would otherwise walk straight past the guard and write `{"facts": []}`
        while returning True. Measuring by consuming instead (`if not list(facts)`) fails the same
        way one step later, with nothing left to write.

        What the guard does NOT cover: emptiness is all it can see. A run that observed the wrong
        thing, or half of what it should have, produces a non-empty list and is written over a
        better recording without complaint. Nothing at this layer knows what the flow was supposed
        to do — see the module docstring on why even the empty/failed distinction has to be kept by
        the caller."""
        path = self.path_for(name)          # validated before the emptiness check, so a bad name
        reason = str(getattr(facts, "reason", "") or "")    # is an error rather than a quiet no-op
        facts = list(getattr(facts, "facts", facts) or [])
        if not facts:
            return Saved(False, reason or "an empty list was handed over with nothing said about "
                                          "whether the run that produced it observed anything")
        self.dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"part": str(part or "").strip(),
                                    "facts": [asdict(f) for f in facts]}, indent=2),
                        encoding="utf-8")
        return Saved(True, reason or f"{len(facts)} facts recorded")


def _parse_fact(raw: object) -> Fact | None:
    """One stored row back into a `Fact`, or None if it is not one.

    `status` is coerced because `classify` compares it numerically and a hand-edited "500" is not
    500. Unknown keys are dropped rather than passed through: a file written by a later version
    must not crash this one on a field it does not have.

    A row from BEFORE `resource_type` existed reads back as `""`, which `classify` treats as "not
    said" and leaves suspicious — the same direction as everything else here. Dropping the field on
    the way back in would instead move every navigation-provoked 404 in an existing recording onto
    the short list the moment it was reloaded."""
    if not isinstance(raw, dict) or not raw.get("url_pattern"):
        return None
    try:
        status = int(raw.get("status") or 0)
    except (TypeError, ValueError):
        return None
    return Fact(method=str(raw.get("method") or ""), url_pattern=str(raw["url_pattern"]),
                status=status, body_shape=str(raw.get("body_shape") or ""),
                kind=str(raw.get("kind") or "response"),
                seen_twice=bool(raw.get("seen_twice", True)),
                resource_type=str(raw.get("resource_type") or ""),
                messages=_messages_of(raw))


def _messages_of(raw: dict) -> tuple[str, ...]:
    """The stored error messages, and nothing else read as a sequence of characters.

    A recording is a file a person can edit and an older version of this code can write, so the
    list has to be checked for being one: `tuple("x is undefined")` is a tuple of nineteen
    characters, which is what trusting a hand-edited string produces."""
    raw_messages = raw.get("messages")
    if not isinstance(raw_messages, list):
        return ()
    return tuple(m for m in raw_messages if isinstance(m, str))
