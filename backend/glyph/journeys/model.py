"""`.glyph/journeys/*.yaml` — the user's file, versioned with the code they describe.

The vocabulary is CLOSED at every level — a step's keys, an expect entry's keys, and the assertion
itself (`saw`, `created`, `absent`, qualified by `within`). Anything else is reported as a problem
rather than ignored, which is the one place this deliberately departs
from `devenv/plan.py`'s `load_override`: that swallows every error into `[]` (plan.py:149-150), so a
malformed file produces nothing a user can see. Here, a journey that silently lost its only
assertion would still report green — the precise failure this whole feature exists to catch. A
file with a problem in it contributes no journey at all, for the same reason: a half-parsed journey
is a green run over the half that survived.

The one thing that is NOT a problem is having no journeys: a project that has never written one is
not misconfigured."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

__all__ = ["ASSERTIONS", "Expect", "Step", "Journey", "load_journeys"]

ASSERTIONS = ("saw", "created", "absent")
_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ms|s|m)?\s*$")
_ACTIONS = ("goto", "click", "type")


@dataclass
class Expect:
    part: str
    kind: str                  # one of ASSERTIONS
    value: str = "carrier"
    within: float = 0.0        # seconds; 0 = no wait


@dataclass
class Step:
    action: str                # one of _ACTIONS
    target: str = ""
    text: str = ""
    expect: list[Expect] = field(default_factory=list)


@dataclass
class Journey:
    name: str
    parts: list[str] = field(default_factory=list)
    account: str = ""
    surface: str = ""
    steps: list[Step] = field(default_factory=list)


def _duration(raw) -> tuple[float, str]:
    m = _DURATION.match(str(raw))
    if not m:
        return 0.0, f"{raw!r} is not a duration (use e.g. 15s, 500ms, 2m)"
    n, unit = float(m.group(1)), (m.group(2) or "s")
    return n * {"ms": 0.001, "s": 1.0, "m": 60.0}[unit], ""


def _expect(raw, where: str, problems: list[str]) -> Expect | None:
    if not isinstance(raw, dict):
        problems.append(f"{where}: an expect entry must be a mapping")
        return None
    part = str(raw.get("part") or "").strip()
    if not part:
        problems.append(f"{where}: an expect entry must name a part")
        return None
    kinds = [k for k in ASSERTIONS if k in raw]
    if len(kinds) != 1:
        # Naming the offending key matters more than the count: `matches_regex` is a plausible
        # thing to write, and "expected exactly one of ..." alone leaves the author hunting.
        unknown = sorted(set(raw) - {"part", "within", *ASSERTIONS})
        problems.append(
            f"{where}: expected exactly one of {', '.join(ASSERTIONS)}"
            + (f" — {', '.join(unknown)} is not part of the vocabulary" if unknown else ""))
        return None
    # The count branch above only fires when the assertion itself is wrong, so a typo in a
    # QUALIFIER — `witin: 15s` — used to pass through with the wait silently 0.0, which fails the
    # moment a part is a beat slower than the browser and blames the part.
    unknown = sorted(set(raw) - {"part", "within", *ASSERTIONS})
    if unknown:
        problems.append(f"{where}: {', '.join(unknown)} is not part of the vocabulary "
                        f"(an expect entry takes part, within, {', '.join(ASSERTIONS)})")
        return None
    within = 0.0
    if "within" in raw:
        within, err = _duration(raw["within"])
        if err:
            problems.append(f"{where}: {err}")
            return None
    return Expect(part=part, kind=kinds[0], value=str(raw[kinds[0]]), within=within)


def _step(raw, where: str, problems: list[str]) -> Step | None:
    if not isinstance(raw, dict):
        problems.append(f"{where}: a step must be a mapping")
        return None
    # Closed at the STEP level too, and checked before the action is: `expcet:` leaves a step that
    # is otherwise perfectly well formed, so the assertions under it disappear without a word and
    # the step clicks a button and asserts nothing. Naming the key is also the better message for
    # `clik:`, which the count below would report only as a missing action.
    unknown = sorted(set(raw) - {*_ACTIONS, "text", "expect"})
    if unknown:
        problems.append(f"{where}: {', '.join(unknown)} is not part of the vocabulary "
                        f"(a step takes {', '.join(_ACTIONS)}, text, expect)")
        return None
    actions = [a for a in _ACTIONS if a in raw]
    if len(actions) != 1:
        problems.append(f"{where}: a step needs exactly one of {', '.join(_ACTIONS)}")
        return None
    action = actions[0]
    step = Step(action=action, target=str(raw[action]), text=str(raw.get("text") or ""))
    for i, e in enumerate(raw.get("expect") or []):
        parsed = _expect(e, f"{where} expect[{i}]", problems)
        if parsed:
            step.expect.append(parsed)
    return step


def load_journeys(working_dir: str) -> tuple[list[Journey], list[str]]:
    """(journeys, problems). A missing directory is not a problem — a malformed file is."""
    d = Path(working_dir or ".") / ".glyph" / "journeys"
    if not d.is_dir():
        return [], []
    # Function-local, like `load_override`'s: pyyaml is a real dependency but nothing in this
    # neighbourhood imports it at module scope.
    import yaml
    out: list[Journey] = []
    problems: list[str] = []
    for path in sorted(d.glob("*.yaml")) + sorted(d.glob("*.yml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception as exc:
            problems.append(f"{path.name}: could not be read as YAML ({exc})")
            continue
        if not isinstance(data, dict) or not str(data.get("name") or "").strip():
            problems.append(f"{path.name}: needs a top-level `name`")
            continue
        before = len(problems)
        j = Journey(name=str(data["name"]).strip(),
                    parts=[str(p) for p in (data.get("parts") or [])],
                    account=str(data.get("as") or ""),
                    surface=str(data.get("surface") or ""))
        for i, s in enumerate(data.get("steps") or []):
            step = _step(s, f"{path.name} step[{i}]", problems)
            if step:
                j.steps.append(step)
        if len(problems) == before:
            out.append(j)
    return out, problems
