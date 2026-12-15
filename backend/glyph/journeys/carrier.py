"""Which value threads a journey through several services — DISCOVERED, never configured.

A hardcoded field name would make this a tool for one product instead of a Glyph capability, so the
rule is purely mechanical (§4.2): a carrier appears in two or more parts, DIFFERS between two runs,
and is stable within a single run. The middle clause is the whole discriminator — it is what
separates an identity from a constant like `queued`, and it needs no model and no product
knowledge. When nothing qualifies, the answer is "none", never a best guess (§4.3).

Two things are allowed to CHOOSE between values that already passed all three clauses — a name the
code scan says crosses a part boundary, and how close together in time the sightings fell. Neither
can add a value to the set, only order it, so a stale scan cannot fabricate a carrier.

Nothing here touches tmux, docker or a browser, which is the only reason §10's claim that this is
"heavily testable without a stack" is true. Keep it that way."""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

__all__ = ["CarrierResult", "find_carrier"]

_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{1,63}")
# Tokens that identify nothing: pure words are the constants this rule exists to reject, and a lone
# digit collides with every line that has ever counted anything. Two digits stay IN, unlike a first
# draft of this file that excluded them — a tenant, an account or an environment id is routinely
# that short, and dropping them here is unrecoverable further down, whereas a two-digit coincidence
# still has all three clauses to survive: it is either in both runs (a constant) or it moves.
_BORING = re.compile(r"^(?:[A-Za-z]+|\d)$")
# What a log line puts between a name and the value it labels: `tenant 99`, `job=4711`,
# `queue: 4711`, `[render-4711]`.
_GAP = r"[\s=:#>\"'\[\(,/-]{0,4}"
# A token that can be READ as the name of the value after it. `heartbeat 5001` labels; `5001 done`
# does not, and neither does a hash.
_WORD = re.compile(r"^[A-Za-z][A-Za-z._-]*$")


@dataclass
class CarrierResult:
    value: str | None
    parts: list[str] = field(default_factory=list)
    reason: str = ""


def _by_part(obs) -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    for o in obs:
        for m in _TOKEN.finditer(o.line):
            t = m.group(0)
            if not _BORING.match(t):
                out[o.part].add(t)
    return out


def _terms(candidates) -> list[str]:
    """A code-scan candidate is a canonical — `renderqueue.id`, `render.jobs`, an event name. The
    line that carries the value says only `renderqueue 4711`, so each segment counts as a name too."""
    out: list[str] = []
    for c in candidates or []:
        raw = str(c)
        for term in [raw, *re.split(r"[./:]", raw)]:
            term = term.strip()
            if len(term) >= 3 and term not in out:
                out.append(term)
    return out


def _labelled(terms: list[str], obs) -> set[str]:
    """The tokens sitting immediately AFTER one of those names.

    Adjacency, not co-occurrence: `job 4711 tenant 99` mentions `tenant` on the same line as both
    values, so "somewhere in a line that names the candidate" selects nothing at all — it is the
    whole line, every time, and the longest token wins by default."""
    found: set[str] = set()
    for term in terms:
        pat = re.compile(re.escape(term) + _GAP + f"({_TOKEN.pattern})", re.IGNORECASE)
        for o in obs:
            found.update(m.group(1) for m in pat.finditer(o.line))
    return found


def _counters(tokens: set[str], obs) -> set[str]:
    """The values that came off a counter, and so identify nothing.

    A counter gives itself away by the word in front of it: `heartbeat 5001` and, further down the
    same run, `heartbeat 5002`. One label, two values — that is what "stable within a single run"
    means, and it is the opposite of counting how OFTEN a value was printed, which an earlier
    version of this clause did. A carrier is printed once per thing that happened to it, so any
    "too many lines" threshold rejects the best-threaded value in the run first. A value nothing
    labelled is left alone: this clause removes only what it can point at."""
    labelled: dict[str, set[str]] = defaultdict(set)
    for o in obs:
        prev = ""
        for m in _TOKEN.finditer(o.line):
            t = m.group(0)
            if t in tokens and _WORD.match(prev):
                labelled[prev.lower()].add(t)
            prev = t
    return {t for seen in labelled.values() if len(seen) > 1 for t in seen}


def _hop(token: str, obs) -> float:
    """Seconds between the two CLOSEST sightings of a token in different parts.

    The question the window asks is the one in this module's docstring — did one part emit this and
    another echo it promptly. First-to-last across the whole run answers a different question: a
    carrier is mentioned again every time something happens to it, so the longer the job runs the
    further outside any window its own identity falls. Nothing reaches here without two parts."""
    at: dict[str, list[float]] = defaultdict(list)
    for o in obs:
        if token in o.line:
            at[o.part].append(o.at)
    # The closest cross-part pair is always adjacent once merged: anything between them is from one
    # of the two parts, and would make a closer pair itself.
    times = sorted((t, p) for p, ts in at.items() for t in ts)
    gaps = [b - a for (a, pa), (b, pb) in zip(times, times[1:]) if pa != pb]
    return min(gaps) if gaps else 0.0


def find_carrier(run_a, run_b, *, candidates: list[str] | None = None,
                 window: float = 30.0) -> CarrierResult:
    # Said nothing and said nothing IDENTIFYING are different answers, and `collect.py` raises
    # rather than return `[]` precisely so the first one cannot be faked. Reporting a talkative
    # stack as mute would throw that away at the first reader.
    if not run_a or not run_b:
        return CarrierResult(None, reason="one of the two runs produced no output at all")
    a, b = _by_part(run_a), _by_part(run_b)
    if not a or not b:
        return CarrierResult(None, reason="one of the two runs printed only words and single digits, "
                                          "so no line in it held anything that could be an identity")

    a_all = set().union(*a.values())
    b_all = set().union(*b.values())

    crossing = {t for t in a_all if sum(1 for p in a if t in a[p]) >= 2}
    if not crossing:
        single = {t for t in a_all if t not in b_all}
        reason = ("every value that changed between runs appeared in only one part"
                  if single else "no value appeared in two or more parts")
        return CarrierResult(None, reason=reason)

    # DIFFERS between runs: present in run A, absent from run B. A value in both is a constant.
    changing = sorted(t for t in crossing if t not in b_all)
    if not changing:
        return CarrierResult(None, reason="every cross-part value was identical in both runs, so all "
                                          "of them are constants rather than identities")

    # Stable within the run: one label that carried two values is a counter, not an identity.
    counters = _counters(set(changing), run_a)
    steady = [t for t in changing if t not in counters]
    if not steady:
        return CarrierResult(None, reason="every cross-part value that changed came off a counter — "
                                          "the same label carried a different one later in the run")

    labelled = _labelled(_terms(candidates), run_a)
    steady = [t for t in steady if t in labelled] or steady
    # `or steady` is what keeps this a PREFERENCE: a carrier whose only two sightings are minutes
    # apart is still returned when nothing nearer qualified.
    steady = [t for t in steady if _hop(t, run_a) <= window] or steady

    best = sorted(steady, key=lambda t: (-len(t), t))[0]
    return CarrierResult(best, parts=sorted(p for p in a if best in a[p]),
                         reason="appears in two or more parts, differs between runs, stable within one")
