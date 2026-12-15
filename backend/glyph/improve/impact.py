"""Who reads the thing that is about to change — with a line to point at for every answer.

A change to a contract is only half done in the repository that owns it. The other half lives in
whoever reads it, and `contract_drift` finds those only AFTER the work, as a warning to a human. This
module asks the same question BEFORE, so the work can be addressed to the right repositories.

Three sources, in cost order:

1. the integration scan, which already matched the seams and recorded the file and line of each end
   — kept only when that line still holds, because the map is dated and says so (`MapAge`);
2. an anchored `git grep`, reusing the three precision rules `contract_drift` measured (anchor of at
   least six characters, the anchor paired only with the subject, an anchor matching more than sixty
   lines in a repository dropped there as a common word);
3. sites a model claims, kept only when this module re-reads that file at that line and finds the
   subject on it.

The rule that holds all three together: never assert what you cannot point at. A fabricated file
cannot produce a line number whose text contains the name.

**Presence is not liveness.** A site says the subject appears there. It never says the reader is
live: Glyph sees only the repositories it was handed, and a route's real consumers are routinely
outside them — a mobile app, a customer's integration, a cron job. Nothing here may be read as
"unused", and no function in this module returns that.

Layer-pure: no `glyph.agent.*` import, no model, and every process comes in through an injected
`run_command(argv, cwd) -> str`.
"""
from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from glyph.improve.contract_drift import _ANCHOR_HIT_CAP, is_source

_RC = Callable[[list[str], str], Awaitable[str]]


@dataclass
class ImpactSite:
    """One place that reads or produces the subject, and where to look at it."""
    part: str
    file: str            # part-relative, exactly as the source recorded it
    line: int
    text: str = ""       # the line itself, stripped, capped — "" when the source carried none
    how: str = ""        # "map" | "search" | "claimed"
    role: str = ""       # "produces" | "consumes" | "" — only the map knows this


def _canon(subject: str) -> str:
    """How two spellings of the same contract are compared: case-folded, and without a leading
    slash, because a route is written `/api/jobs` in a framework and `api/jobs` in a caller. It is
    NOT a substring match — `/api/job` must not find `/api/jobs`."""
    return (subject or "").strip().lstrip("/").casefold()


def _confirm(part: str, rel: str, lineno: int, parts: dict[str, str], want: str) -> tuple[str, str]:
    """Read `rel` at `lineno` inside `part`, and hand back that line when the subject is on it.

    Returns `("<the line>", "")` when the site holds and `("", "<why>")` when it does not. This is
    the ONE reading in the module, on purpose: a site a model claimed and a site the map recorded
    are both assertions about a file, and both are worth exactly as much as the line they point at.

    `want` is a canonical subject (`_canon`). An empty one confirms nothing — `"" in text` is true
    of every line in every file, so a missing subject would verify whatever it was handed.
    """
    if not want:
        return "", "no subject to look for"
    root = (parts or {}).get(part)
    if not root:
        return "", "not a part of this project"
    base = os.path.abspath(root)
    target = os.path.abspath(os.path.join(base, rel))
    if target != base and not target.startswith(base + os.sep):
        return "", "outside the repository"
    try:
        with open(target, encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
    except OSError:
        return "", "no such file"
    if lineno < 1 or lineno > len(lines):
        return "", "no such line"
    text = lines[lineno - 1]
    if want not in text.casefold():
        return "", "the subject is not on that line"
    return text.strip()[:200], ""


def _site(raw, how: str) -> ImpactSite | None:
    if not isinstance(raw, dict):
        return None
    part = str(raw.get("part") or "")
    if not part:
        return None
    try:
        line = int(raw.get("line") or 0)
    except (TypeError, ValueError):
        line = 0
    return ImpactSite(part=part, file=str(raw.get("file") or ""), line=line,
                      text=str(raw.get("text") or "")[:200], how=how,
                      role=str(raw.get("role") or ""))


def sites_from_scan(subject: str, scan: dict) -> list[ImpactSite]:
    """Every end of every seam in the last integration scan whose canonical is this subject.

    Free: the scan already did the finding and stored the evidence. What it cannot tell you is how
    long ago that was — `scan_age` (below) answers that, and the caller must ask.
    """
    want = _canon(subject)
    if not want:
        return []
    out: list[ImpactSite] = []
    for edge in (scan or {}).get("edges") or []:
        if not isinstance(edge, dict):
            continue
        if _canon(str(edge.get("canonical") or "")) != want:
            continue
        for key in ("producers", "consumers"):
            ends = edge.get(key)
            if not isinstance(ends, list):
                continue
            for raw in ends:
                s = _site(raw, "map")
                if s is None:
                    continue
                if not s.role:
                    s.role = "produces" if key == "producers" else "consumes"
                out.append(s)
    return out


@dataclass
class MapAge:
    """How much has happened in each repository since the map was built.

    The scan file carries no timestamp of its own, so its mtime is the honest answer. Measured on a
    real four-repository solution: a scan 23 days old with 159 commits under it, and nothing
    anywhere saying so. A map that is quietly old is worse than no map, because the search that
    would have found the truth never runs.
    """
    scanned_at: float = 0.0
    moved: dict[str, int] = field(default_factory=dict)

    @property
    def stale_parts(self) -> list[str]:
        """Parts with at least one commit since the scan. A part git could not answer for is NOT
        here — absent means "could not tell", which a caller must not read as "unchanged"."""
        return sorted(p for p, n in self.moved.items() if n > 0)


async def scan_age(scan_path: str, parts: dict[str, str], *, run_command: _RC) -> MapAge:
    """When the map was written, and how far each repository has moved since.

    No scan on disk is `scanned_at == 0.0` with nothing in `moved` — there is no map to be stale,
    and the caller must not read that as fresh.
    """
    try:
        at = os.path.getmtime(scan_path)
    except OSError:
        return MapAge()
    moved: dict[str, int] = {}
    for part, root in (parts or {}).items():
        if not root:
            continue
        out = (await run_command(
            ["git", "rev-list", "--count", f"--since=@{int(at)}", "HEAD"], root) or "").strip()
        # `run_command` returns non-zero output as text, so a failure arrives as a git message, not
        # as a raise. Anything that is not a plain number means "could not tell" and is left out.
        if out.isdigit():
            moved[part] = int(out)
    return MapAge(scanned_at=at, moved=moved)


@dataclass
class Search:
    """What the search found, and — separately — where it actually ran.

    The two are not the same list, and the difference is the whole reason this type exists. A
    repository the search never reached (the cap ended it first), one git refused to answer for, and
    one where the subject matched so much it was dropped as a common word all contribute no site —
    and none of them was measured. Reporting them as searched turns "could not measure" into "looked
    and found nothing", which §3.1 forbids in so many words.
    """
    sites: list[ImpactSite] = field(default_factory=list)
    searched: list[str] = field(default_factory=list)
    capped: bool = False     # the cap stopped the search; a capped answer is not a complete one


async def sites_from_search(subject: str, parts: dict[str, str], *,
                            run_command: _RC, cap: int = 40) -> Search:
    """Every source line in these repositories that mentions the subject.

    The precision rules are `contract_drift`'s, because they are the ones that were MEASURED — three
    true readers on a real rename and zero false positives across eleven control commits. Two of
    them apply here unchanged:

    - only files a program actually reads count (`is_source`), because a lock file or a minified
      bundle mentioning a name says nothing about who reads it;
    - an anchor matching more than `_ANCHOR_HIT_CAP` lines in a repository is a common word THERE
      and is dropped for that repository only — the same subject can be distinctive next door.

    The third — pairing an anchor with the names removed from the same file — belongs to the
    after-the-fact question and has no counterpart here: the subject IS the anchor.

    A repository that cannot be searched contributes nothing. That is under-reporting, which is the
    acceptable direction; it is never an assertion that nothing reads the subject there — and
    `Search.searched` is how a caller tells the two apart.
    """
    needle = (subject or "").strip().lstrip("/")
    if not needle:
        return Search()
    out: list[ImpactSite] = []
    searched: list[str] = []
    for part, root in sorted((parts or {}).items()):
        if not root:
            continue
        if len(out) >= cap:
            # The cap ended the search before this repository, which therefore was never grepped.
            return Search(sites=out, searched=searched, capped=True)
        hits = await run_command(["git", "grep", "-n", "-i", "-F", "--", needle], root)
        lines = [h for h in (hits or "").splitlines() if h]
        if len(lines) > _ANCHOR_HIT_CAP:
            continue     # a common word HERE: dropped for this repository, and not searched in it
        rows = [bits for bits in (h.split(":", 2) for h in lines)
                if len(bits) == 3 and bits[1].strip().isdigit()]
        if lines and not rows:
            # `run_command` hands a refusal back as TEXT ("fatal: not a git repository"), which
            # looks exactly like no hit at all. Output that is not a single `path:line:text` row is
            # git talking, not git answering, so this repository was not measured.
            continue
        searched.append(part)
        for bits in rows:
            if not is_source(bits[0]):
                continue
            out.append(ImpactSite(part=part, file=bits[0], line=int(bits[1]),
                                  text=bits[2].strip()[:200], how="search"))
            if len(out) >= cap:
                return Search(sites=out, searched=searched, capped=True)
    return Search(sites=out, searched=searched)


def verify_claimed(claims: list[dict], parts: dict[str, str], subject: str
                   ) -> tuple[list[ImpactSite], list[dict]]:
    """Keep a claimed site only when that file, at that line, really contains the subject.

    This is the rule "never assert what you cannot point at", made mechanical. A model decides where
    to look — which is the half a regex cannot do — and code does the finding. A model that names a
    plausible-looking file cannot also produce a line number whose text contains the name, so an
    invented site falls on the floor rather than becoming work addressed to a repository.

    Returns `(kept, dropped)`. Dropped rows carry a `why` and are meant to be SHOWN: a claim that
    failed is information about the search, and silently discarding it is how a model's confident
    wrongness becomes invisible.

    An empty subject verifies NOTHING and keeps nothing. `""` is a substring of every line ever
    written, so without this rule a caller that lost its subject — or passed `"/"` — would have
    every claim handed back to it as confirmed, by the one function whose whole job is to doubt.
    """
    kept: list[ImpactSite] = []
    dropped: list[dict] = []
    want = _canon(subject)

    def _drop(c, why):
        dropped.append({"part": str(c.get("part") or ""), "file": str(c.get("file") or ""),
                        "line": int(c.get("line") or 0), "why": why})

    for c in claims or []:
        if not isinstance(c, dict):
            continue
        part, rel = str(c.get("part") or ""), str(c.get("file") or "")
        try:
            lineno = int(c.get("line") or 0)
        except (TypeError, ValueError):
            lineno = 0
        text, why = _confirm(part, rel, lineno, parts, want)
        if why:
            _drop(c, why)
            continue
        kept.append(ImpactSite(part=part, file=rel, line=lineno, text=text, how="claimed"))
    return kept, dropped


@dataclass
class ImpactResult:
    """Where a change to this subject has to reach, and what that answer rests on."""
    sites: list[ImpactSite]
    dropped: list[dict]
    age: MapAge
    #: The repositories the search actually ran in and got an answer from — NOT every repository
    #: that has a root. A part missing from here was not measured, whatever `sites` says.
    searched: list[str]
    capped: bool = False     # the search stopped at its cap: this answer is incomplete, and says so

    @property
    def parts(self) -> list[str]:
        return sorted({s.part for s in self.sites if s.part})


def _key(s: ImpactSite) -> tuple:
    return (s.part, s.file, s.line)


async def find_impact(subject: str, parts: dict[str, str], *, scan: dict, scan_path: str,
                      run_command: _RC, claims: list[dict] | None = None,
                      cap: int = 40) -> ImpactResult:
    """Every place a change to `subject` has to reach, from all three sources.

    The search runs EVEN WHEN the map answered. The map is a starting point, not the answer: a
    repository it knows nothing about is precisely the one a contract change breaks silently, and a
    map is only ever as fresh as the last scan (`age`).

    One place is one site: when two sources find the same `(part, file, line)`, the cheapest one
    that found it is what the result records. Cheapest first is also truest first — a map site was
    matched by a parser, a search site by a grep, a claimed site by a model whose word was checked.

    Cheapest first only holds because EVERY source is checked the same way. A map site is read at
    its line before it is kept, exactly as a claimed site is: the map is dated by construction
    (`MapAge` measured one 23 days old with 159 commits under it), so a line it recorded may have
    moved or gone, and preferring it over the grep hit that just proved itself would be preferring
    the older of two answers. A map site that no longer holds is dropped into `dropped` with the
    reason, never quietly kept.
    """
    want = _canon(subject)
    seen: dict[tuple, ImpactSite] = {}
    dropped: list[dict] = []
    for s in sites_from_scan(subject, scan):
        text, why = _confirm(s.part, s.file, s.line, parts, want)
        if why:
            dropped.append({"part": s.part, "file": s.file, "line": s.line,
                            "why": f"the map recorded it, but {why}"})
            continue
        s.text = text          # the map carries no text of its own; the confirmed line is it
        seen.setdefault(_key(s), s)
    search = await sites_from_search(subject, parts, run_command=run_command, cap=cap)
    for s in search.sites:
        seen.setdefault(_key(s), s)
    kept, claim_drops = verify_claimed(claims or [], parts, subject)
    dropped.extend(claim_drops)
    for s in kept:
        seen.setdefault(_key(s), s)
    age = await scan_age(scan_path, parts, run_command=run_command)
    sites = sorted(seen.values(), key=lambda s: (s.part, s.file, s.line))
    return ImpactResult(sites=sites, dropped=dropped, age=age,
                        searched=list(search.searched), capped=search.capped)
