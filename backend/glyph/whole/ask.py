"""The questions a test run may ask, each at the point of use and remembered only when it should be.

1. **May it start the project's services in the person's own checkouts?** (`live_consent`) — once per
   project, remembered with its source. Without a yes, nothing is started: the result says "not
   measured" and the gap list says why.
2. **A part would not start — what now?** (`decide_down`) — only "leave it out" is ever remembered,
   with the fingerprint of how that part starts (the start command AND the script, recipe or file it
   runs), so a change to its start instructions asks again (docs/harness.md law 3;
   `knowledge/project_facts.ask_once`). No asker, or an empty answer, is "undecided": the part is
   left out THIS time and the result says so — never guessed, never remembered.

A port someone else holds is not a question: it is the machine's state, said as such ("port N is in
use by …; try again when it is free"), never remembered and never a gap.

Nothing runs while a question waits: the system is stopped and the project's lock released first,
and started again from scratch with the answers (`start_deciding`). The person's time at a question
is theirs, not the tool's (`waiting_for_person`).
"""
from __future__ import annotations

import hashlib
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from glyph.devenv.plan import COMPOSE_FILES, Service, resolve_project_plan
from glyph.knowledge.project_facts import ProjectFacts, ask_once
from glyph.whole.run import WholeRun, _last_line, whole_system

KEY = "whole_system.down.{part}"
CONSENT_KEY = "whole_system.live_run"


def _start_sources(root: str) -> bytes:
    """The bytes of everything detection reads to know how a part starts: `package.json`'s scripts,
    the Makefile, the Procfile, the compose file and `.glyph/dev-env.yaml`. `npm run dev` and
    `make dev` name a script; the script's body is what actually changes."""
    base = Path(root or ".")
    out = []
    try:
        scripts = (json.loads((base / "package.json").read_text(encoding="utf-8")) or {}).get("scripts")
        out.append(b"package.json:" + json.dumps(scripts, sort_keys=True).encode("utf-8"))
    except (OSError, ValueError, AttributeError):
        pass
    for name in ("Makefile", "Procfile", *COMPOSE_FILES, ".glyph/dev-env.yaml"):
        try:
            out.append(name.encode() + b":" + (base / name).read_bytes())
        except OSError:
            pass
    return b"\0".join(out)


def fingerprint(services: list[Service], root: str) -> str:
    """How a part starts, as a hash: its services' (name, start, ready, stand_in) and the source
    bytes of every file its start instructions come from (`_start_sources`). A change to any of it
    makes a remembered "leave it out" stale."""
    h = hashlib.sha1()
    for s in services:
        h.update(json.dumps([s.name, s.start, s.ready, s.stand_in], sort_keys=True,
                            default=str).encode("utf-8"))
    h.update(_start_sources(root))
    return h.hexdigest()[:16]


def part_fingerprints(parts: list[tuple[str, str]]) -> dict[str, str]:
    usable = [(str(n), str(r)) for n, r in (parts or []) if str(r or "").strip()]
    plan = resolve_project_plan(usable, for_test=True)
    out = {}
    for name, root in usable:
        mine = [s for s in plan if (s.part or (usable[0][0] if len(usable) == 1 else "")) == name]
        out[name] = fingerprint(mine, root)
    return out


def _options(part: str) -> list[str]:
    return [f"Leave {part} out of test runs until how it starts changes",
            f"Stop — I will make {part} start, or declare a stand-in in its .glyph/dev-env.yaml",
            "Try it again now"]


@dataclass
class Decision:
    choice: str          # "leave_out" | "stop" | "retry" | "undecided"
    answer: str = ""     # what the person said, verbatim ("" when nobody was asked)
    said: str = ""       # "you said on <date>" for a remembered answer


def remembered_leave_out(facts: ProjectFacts, part: str, fp: str) -> str:
    """"you said on <date>" when a still-true "leave it out" is remembered for this part, else ""."""
    fact = facts.get(KEY.format(part=part))
    if fact is None or not fact.value.startswith("leave out @") or not fact.value.endswith("@" + fp):
        return ""
    return f"you said on {fact.at}" if fact.source == "asked" else facts.describe(fact)


async def decide_down(part: str, reason: str, fp: str, *, facts: ProjectFacts, asker) -> Decision:
    from glyph.agent.humanwait import waiting_for_person
    from glyph.knowledge.gaps import mask_secrets
    key = KEY.format(part=part)
    said = remembered_leave_out(facts, part, fp)
    if said:
        return Decision("leave_out", "", said)
    if asker is None:
        return Decision("undecided")
    first = mask_secrets(_last_line(reason) or "it stopped before it was ready")
    question = f"{part} would not start for a test run: {first}. What should I do?"
    options = _options(part)
    with waiting_for_person():
        fact = await ask_once(facts, key, question, options, asker=asker,
                              still_true=lambda v: v.startswith("leave out @") and v.endswith("@" + fp),
                              recommended=options[0])
    if fact is None:
        return Decision("undecided")
    answer = fact.value
    if answer == options[0]:
        facts.set(key, f"leave out @{fp}", source="asked")
        return Decision("leave_out", answer)
    facts.forget(key)                    # only "leave it out" is ever remembered
    if answer == options[2]:
        return Decision("retry", answer)
    return Decision("stop", answer)      # option 2, or a typed answer — read by the model verbatim


def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


@dataclass
class Consent:
    allowed: bool
    said: str = ""       # how the yes is known ("you said on …"), or the person's no, verbatim


async def live_consent(facts: ProjectFacts, asker, part_names: list[str]) -> Consent:
    """May a test run start this project's services in the person's own checkouts? Asked once per
    project; only a yes is remembered, with its source. No asker and no remembered yes is a no for
    this run — never guessed."""
    from glyph.agent.humanwait import waiting_for_person
    fact = facts.get(CONSENT_KEY)
    if fact is not None and fact.value == "yes":
        return Consent(True, f"you said on {fact.at}" if fact.source == "asked"
                       else facts.describe(fact))
    if asker is None:
        return Consent(False)
    options = ["Yes — start them in my checkouts for test runs of this project",
               "No — do not start anything in my checkouts"]
    question = (f"To test the project as a whole, Glyph starts {_and(part_names)} from their own "
                "start instructions in your checkouts — they may write files there (logs, caches, "
                "build output) — and stops them again afterwards. May it do that for test runs of "
                "this project?")
    with waiting_for_person():
        got = await ask_once(facts, CONSENT_KEY, question, options, asker=asker,
                             still_true=lambda v: v == "yes", recommended=options[0])
    if got is None:
        return Consent(False)
    if got.value in ("yes", options[0]):
        facts.set(CONSENT_KEY, "yes", source="asked")
        return Consent(True, "you said just now")
    facts.forget(CONSENT_KEY)            # a no is this run's answer, not a switch to keep up
    return Consent(False, got.value)


def allow_live(facts: ProjectFacts, source: str) -> None:
    """The person's yes given outside a conversation (`glyph system check --allow-live`)."""
    facts.set(CONSENT_KEY, "yes", source=source)


@dataclass
class Deciding:
    left_out: dict[str, str] = field(default_factory=dict)    # part -> why, in plain words
    answers: dict[str, str] = field(default_factory=dict)     # part -> what the person said
    retried: list[str] = field(default_factory=list)
    stop: bool = False
    stopped_on: str = ""                                      # the part the person stopped on


@asynccontextmanager
async def start_deciding(project_id: str, parts: list[tuple[str, str]], *, project_dir: str,
                         facts: ProjectFacts, asker, gaps, smoke, run_command,
                         live_roots: dict[str, str] | None = None, ask: bool = True,
                         poll: float = 0.2, timeout_override: float | None = None):
    """Start the whole system and settle each part that is not up.

    - A remembered "leave it out" is honoured without asking: the part is not even started.
    - A part whose port someone else holds is left out this time, said as such, never asked about.
    - A part that would not start is asked about — with NOTHING running and the lock released: the
      run is stopped first, the questions asked, and the system started again from scratch with the
      answers (a retried part once more; a part still down after that is left out this time).
    - `ask=False`, or no asker: nobody is asked; a down part is left out this time.

    Yields `(run, deciding)`; the run is stopped by `whole_system`'s own `finally`. When the person
    chooses to stop, the run yielded is the stopped first one, for its rows."""
    fps = part_fingerprints(parts)
    skip: dict[str, str] = {}
    for part, fp in fps.items():
        said = remembered_leave_out(facts, part, fp)
        if said:
            skip[part] = said
    deciding = Deciding(left_out=dict(skip))
    may_ask = ask and asker is not None
    pending: dict[str, str] = {}
    for attempt in (1, 2):
        async with whole_system(project_id, parts, project_dir=project_dir, smoke=smoke,
                                run_command=run_command, gaps=gaps, live_roots=live_roots,
                                poll=poll, timeout_override=timeout_override,
                                skip_parts=skip) as run:
            for part, rows in run.blocked().items():
                deciding.left_out[part] = f"{rows[0].reason}; try again when it is free"
            down = {p: rows for p, rows in run.down().items() if p not in deciding.left_out}
            if attempt == 1 and down and may_ask:
                pending = {p: rows[0].reason for p, rows in down.items()}
            else:
                for part, rows in down.items():
                    last = _last_line(rows[0].reason) or "no output"
                    if part in deciding.retried:
                        why = f"it still would not start after one more try — {last}"
                    elif may_ask:
                        why = f"it would not start on the second start — {last}; left out this time"
                    else:
                        why = f"nobody could be asked, so it is left out this time — {last}"
                    deciding.left_out[part] = why
                run._ctx["left_out"] = dict(deciding.left_out)
                yield run, deciding
                return
        # Leaving the block stopped every part and released the lock: nothing runs while we ask.
        for part, reason in pending.items():
            decision = await decide_down(part, reason, fps.get(part, ""), facts=facts, asker=asker)
            if decision.answer:
                deciding.answers[part] = decision.answer
            if decision.choice == "leave_out":
                deciding.left_out[part] = decision.said or (
                    "you chose to leave it out; it would not start — "
                    + (_last_line(reason) or "no output"))
                skip[part] = deciding.left_out[part]
            elif decision.choice == "retry":
                deciding.retried.append(part)
            elif decision.choice == "stop":
                deciding.stop, deciding.stopped_on = True, part
                break
            else:
                deciding.left_out[part] = ("nobody could be asked, so it is left out this time — "
                                           + (_last_line(reason) or "no output"))
                skip[part] = deciding.left_out[part]
        if deciding.stop:
            run._ctx["left_out"] = dict(deciding.left_out)
            yield run, deciding
            return


def part_state(run: WholeRun, part: str) -> str:
    if part in run._ctx.get("left_out", {}):
        return "left_out"
    if part in run.without_services:
        return "no_start"
    rows = run.rows_for(part)
    if part in run.blocked():
        return "port_in_use"
    if part in run.down():
        return "down"
    if not any(r.state in ("ready", "shared", "stopped") for r in rows):
        return "nothing_to_start"            # e.g. only an editor, which a test does not cross
    if any(r.state == "not-started" for r in rows):
        return "partial"
    return "ready"
