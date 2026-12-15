"""Turn a project scan into proposals: run the applicable verifiable-tier scanners, map each finding
onto its file path, and normalize to Proposals.
Deterministic + deduped; the id is a stable hash of (tool, rule_id, file, line) so re-scans are stable."""
from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from glyph.knowledge.improve import Finding, Proposal
from glyph.improve.sources import run_scanners
from glyph.improve.sweeps import is_swept

_RISK = {"low": "low", "med": "med", "high": "high"}
_SEV_RANK = {"low": 1, "med": 2, "high": 3}
# A whole-repo lint run can emit thousands of low-severity nits (ruff hardcodes every finding to
# "low"), which would drown the real security/dependency findings. Cap each category and keep the
# highest-severity ones; the counts below make the truncation visible instead of silent.
_SCAN_CAP = 25
#: What an unlocated finding is "in", per category — a dependency vuln lives in the manifests, a build
#: failure in the project as a whole. Only used when the finding carries no file.
_WHOLE = {"dependencies": "dependencies"}


@dataclass
class ScanResult:
    proposals: list[Proposal] = field(default_factory=list)
    total: int = 0                 # distinct findings before the severity floor / cap / sweep
    dropped_severity: int = 0      # removed for being below min_severity
    dropped_cap: int = 0           # removed by the per-category cap
    dropped_swept: int = 0         # removed because the file was unchanged since a sweep marker

    @property
    def shown(self) -> int:
        return len(self.proposals)


def _proposal_id(f: Finding, part: str = "") -> str:
    """Stable identity for a finding, including WHICH repository it was found in.

    `file` is relative to the scanned directory, so two parts of one solution routinely produce the
    same key — `package.json` with the same advisory is the ordinary case. Without the part, one
    repository's finding takes the other's identity and the user is told about half of what was
    found. The part is appended only when there is one, so a single-repository project keeps
    byte-identical ids and a dismissal made before this still sticks."""
    key = f"{f.tool}|{f.rule_id}|{f.file}|{f.line}"
    if part:
        key = f"{key}|{part}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def _area_for(file: str) -> str:
    return file or ""


def _dependency_change(f: Finding) -> str:
    """What to actually do about a vulnerable package — for EVERY copy of it that is installed.

    A package is often vulnerable in more than one place at once (tar-fs: 2.1.2 via
    `sharp > prebuild-install` and 3.0.8 via `sharp`), and each copy needs its own override. Naming
    only the first asks for a fraction of the job — and the gate then judges the fix against all of
    it, so the run is rejected for doing exactly what it was told."""
    affected = f.meta.get("affected") or []
    if not affected:
        return f"Resolve the {f.tool} advisory for `{f.rule_id}` without changing unrelated behavior."
    parts = []
    for a in affected:
        target = f"a version matching `{a['needs']}`" if a.get("needs") else "a patched version"
        vias = a.get("vias") or ([a["via"]] if a.get("via") else [])
        via = f" (pulled in via `{vias[0]}`" if vias else ""
        if len(vias) > 1:
            # The detail that decides whether a scoped override is even the right tool.
            via += f", and {len(vias) - 1} other route(s): " + ", ".join(f"`{v}`" for v in vias[1:])
        parts.append(f"{a['installed']} → {target}{via + ')' if vias else ''}")
    head = (f"Update `{f.rule_id}`: " + "; ".join(parts) + ".")
    if any(a.get("via") for a in affected):
        head += (f" `{f.rule_id}` is not a direct dependency, so bump the parent or add a "
                 f"package-manager override for each.")
    if len(affected) > 1:
        head += " They are separate copies: fixing one leaves the other reported."
    multi = max((len(a.get("vias") or []) for a in affected), default=0)
    if multi > 1:
        head += (f" One copy arrives by {multi} routes, so a scoped override pinned to a single "
                 f"parent will not cover it — scope it to every route, or don't scope it at all.")
    return head


def _planned_change(f: Finding) -> str:
    if f.category == "dependencies":
        return _dependency_change(f)
    where = f.file or _WHOLE.get(f.category, "the project")
    return f"Resolve {f.tool} {f.rule_id} in {where} without changing unrelated behavior."


def _title(f: Finding) -> str:
    # `_short_title` trims on a word boundary: a message chopped at exactly 80 characters produced
    # titles ending "…is predictable w", which is how issue #73 went out.
    from glyph.improve.issues import _short_title
    msg = _short_title(f.message, 80)
    loc = f":{f.line}" if f.line else ""
    where = f"{f.file}{loc}" if f.file else f.rule_id
    return f"[{f.rule_id}] {msg} ({where})" if f.file else f"[{f.tool}] {f.rule_id}: {msg}"


def _to_proposal(pid: str, f: Finding, part: str = "") -> Proposal:
    return Proposal(
        id=pid, category=f.category, area=_area_for(f.file),
        title=_title(f), rationale=f.message,
        planned_change=_planned_change(f),
        tier="verifiable",
        source={**f.meta,                          # advisory ids, version ranges, dependency path…
                "tool": f.tool, "rule_id": f.rule_id, "file": f.file, "line": f.line,
                "severity": f.severity},
        est_risk=_RISK.get(f.severity, "med"), status="proposed", found_by="scanner", part=part)


async def scan_project(working_dir: str, categories: set[str],
                       run_command: Callable[[list[str], str], Awaitable[str]],
                       *, cap: int = _SCAN_CAP, min_severity: str = "low",
                       part: str = "",
                       changed_files: dict[tuple[str, str], set[str]] | None = None) -> ScanResult:
    """Run the applicable scanners, then apply a sweep filter, a severity floor and a per-category cap
    so a noisy whole-repo lint run can't bury the important findings. Deterministic: within a
    category, higher severity survives first, ties keep scanner order (a stable sort). Counts report
    what was dropped and why.

    `changed_files` maps a (part, STOCK category) pair — see glyph.improve.sweeps — to the set of
    files touched since THAT part's sweep marker, ALREADY resolved and computed by the caller
    (server.py runs `git diff --name-only <marker>`, in that part's own repository, after confirming
    the marker's commit still resolves there). `part` is `scan_project`'s own part argument — the
    same value already threaded into `_proposal_id`, for the same reason: a commit sha, like a
    dedup key, only ever means something in ONE repository. A pair missing from `changed_files`
    means "no marker for this part/category, or its commit no longer resolves" — either way,
    unswept: every finding in that category is reported, unchanged from before this parameter
    existed. `is_swept` also refuses to suppress anything outside bugfix/security, so a marker
    written for `dependencies` or `build` (the two STREAM categories, which must keep reporting
    everything forever) is inert even if one somehow exists."""
    findings = await run_scanners(working_dir, categories, run_command)
    floor = _SEV_RANK.get(min_severity, 1)

    seen: set[str] = set()
    by_cat: dict[str, list[tuple[str, Finding]]] = defaultdict(list)
    total = 0
    dropped_severity = 0
    dropped_swept = 0
    for f in findings:
        pid = _proposal_id(f, part)
        if pid in seen:
            continue
        seen.add(pid)
        total += 1
        if is_swept(f.category, f.file, part, changed_files):
            dropped_swept += 1
            continue
        if _SEV_RANK.get(f.severity, 1) < floor:
            dropped_severity += 1
            continue
        by_cat[f.category].append((pid, f))

    proposals: list[Proposal] = []
    dropped_cap = 0
    for items in by_cat.values():
        items.sort(key=lambda t: _SEV_RANK.get(t[1].severity, 1), reverse=True)  # stable → ties keep order
        if cap and len(items) > cap:
            dropped_cap += len(items) - cap
            items = items[:cap]
        proposals.extend(_to_proposal(pid, f, part) for pid, f in items)

    return ScanResult(proposals=proposals, total=total, dropped_severity=dropped_severity,
                      dropped_cap=dropped_cap, dropped_swept=dropped_swept)


async def scan_solution(parts: list[tuple[str, str]], categories: set[str],
                        run_command: Callable[[list[str], str], Awaitable[str]],
                        *, cap: int = _SCAN_CAP, min_severity: str = "low",
                        changed_files: dict[tuple[str, str], set[str]] | None = None
                        ) -> ScanResult:
    """Scan every repository of a solution, and say which one each finding came from.

    The Improve scan read the project's single root, so a four-repo solution had ONE repository
    examined and the result reported as the project's. Each part's findings now carry its name,
    which is what lets Fix, Merge and PR act in the right repository rather than in whichever
    directory the project happened to point at.

    The cap applies PER PART, deliberately: a noisy repository must not be able to bury a quiet
    one's findings, which a single shared cap would let it do. The dropped counts still add up
    across the solution, so a capped scan stays as loud as it was.

    `changed_files` is the SAME (part, category) -> files-touched map `scan_project` takes, passed
    through UNCHANGED to every part — each `scan_project` call supplies its own `part` when it looks
    a pair up, exactly the way `_proposal_id` disambiguates by part without the caller pre-slicing
    anything per repository. A pair naming a part not being scanned here is simply never looked up."""
    out = ScanResult()
    for name, root in parts:
        if not root:
            continue
        one = await scan_project(root, categories, run_command, cap=cap,
                                 min_severity=min_severity, part=name,
                                 changed_files=changed_files)
        out.proposals.extend(one.proposals)
        out.total += one.total
        out.dropped_severity += one.dropped_severity
        out.dropped_cap += one.dropped_cap
        out.dropped_swept += one.dropped_swept
    return out
