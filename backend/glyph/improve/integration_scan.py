"""Walk a solution's parts, run every extractor, and join the ends into edges.

Deterministic end to end — no model is consulted anywhere, which is why the whole layer is testable
without one. Mirrors improve/component_graph.py: recover the real graph, then report what could not
be checked instead of pretending the silence means agreement."""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from pathlib import Path

from glyph.improve import extract_events, extract_http, extract_literal, extract_php, extract_schema
from glyph.knowledge.improve import Proposal
from glyph.knowledge.integrations import Edge, Site, Skip, edge_key, is_skipped, is_test_path, note_skip
from glyph.knowledge.orientation import Orientation

CATEGORY = "integration"
TIER = "advisory"          # code-enforced: path_for sends this tier to Plan, so nothing auto-runs

#: Extensions with no extractor. Reported per part so a blind spot is visible rather than silent.
_UNCHECKED_EXT = {".go", ".rs", ".java", ".kt", ".swift", ".cs", ".rb", ".c", ".cpp", ".h", ".hpp",
                  ".scala", ".ex", ".exs", ".dart", ".m", ".mm"}


def _unchecked(parts: dict[str, str | Path],
                build_dirs: dict[str, list[str]] | None = None) -> dict[str, list[str]]:
    out: dict[str, list[str]] = defaultdict(list)
    for part, root in parts.items():
        root = Path(root)
        part_build_dirs = (build_dirs or {}).get(part)
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix not in _UNCHECKED_EXT:
                continue
            rel = path.relative_to(root)
            if is_skipped(rel, part_build_dirs) or is_test_path(rel):
                continue
            out[path.suffix].append(f"{part}/{str(rel).replace(chr(92), '/')}")
    return dict(out)


def _guarded(label: str, part: str, sink: list[Skip] | None, fn, /, *args, **kwargs) -> list[Site]:
    """Run one extractor. If it raises, the OTHER extractors' evidence is still worth having, so the
    failure becomes a reported blind spot instead of a discarded scan (and, at the endpoint, a 500).
    Recording it matters as much as surviving it: a part whose extractor died looks exactly like a
    part with nothing to find."""
    try:
        return fn(*args, **kwargs)
    except Exception as exc:                       # noqa: BLE001 - any extractor bug, deliberately
        note_skip(sink, part, "(whole part)", "extractor-error",
                  f"{label} raised {type(exc).__name__}: {exc}")
        return []


def _effective_build_dirs(parts: dict[str, str | Path], build_dirs: dict[str, list[str]] | None,
                          orientation: dict[str, Orientation] | None) -> dict[str, list[str]]:
    """Merge a caller-supplied per-part override with each part's own orientation. Excluding a
    directory is monotonic — one more source of "this is build output" only narrows what gets
    scanned, never lets something back in — so the two sources simply union rather than one
    replacing the other. Keeps the existing `build_dirs=` kwarg working exactly as before for a
    caller with no Orientation object at all."""
    out: dict[str, list[str]] = {}
    for part in parts:
        o = (orientation or {}).get(part)
        combined = list((build_dirs or {}).get(part) or []) + list(o.build_dirs if o else [])
        if combined:
            out[part] = combined
    return out


def _sites(parts: dict[str, str | Path], artisan=None,
           skipped: list[Skip] | None = None,
           build_dirs: dict[str, list[str]] | None = None,
           orientation: dict[str, Orientation] | None = None) -> list[Site]:
    """`build_dirs` here is already the effective, merged-with-orientation dict (see
    `_effective_build_dirs`) — every extractor that takes a build_dirs list gets the same answer.
    `orientation` is consulted directly only for what has no other source: a part's path_prefixes
    (extract_php) and its own_hosts (extract_http)."""
    sites: list[Site] = []
    for part, root in parts.items():
        o = (orientation or {}).get(part)
        part_build_dirs = (build_dirs or {}).get(part)
        sites += _guarded("extract_php", part, skipped,
                          extract_php.extract, part, root, artisan=artisan, skipped=skipped,
                          path_prefixes=(o.path_prefixes if o else None))
        sites += _guarded("extract_http", part, skipped,
                          extract_http.extract, part, root, skipped=skipped,
                          build_dirs=part_build_dirs, own_hosts=(o.own_hosts if o else None))
        sites += _guarded("extract_schema", part, skipped,
                          extract_schema.extract, part, root, skipped=skipped,
                          build_dirs=part_build_dirs)
        sites += _guarded("extract_events", part, skipped,
                          extract_events.extract, part, root, skipped=skipped,
                          build_dirs=part_build_dirs)
    sites += _guarded("extract_literal", "*", skipped,
                      extract_literal.extract_all, parts, skipped=skipped, build_dirs=build_dirs)
    return sites


def _dedup_skips(skips: list[Skip]) -> list[dict]:
    """The same oversized file is refused by every extractor that wanted it, and reporting it four
    times says nothing extra. Keyed on the blind spot itself, not on who tripped over it.

    `detail` is part of that key, and carries the extractor's identity for an extractor-error. Without
    it, one bad orientation value failing four extractors for the same part collapsed onto a single
    key of (part, "(whole part)", "extractor-error", 0) — extract_http was reported and the identical
    failures in extract_schema and extract_events were invisible, so the map looked blind in one
    place while it was blind in three. The shared blind spots are unaffected: every extractor words a
    size, syntax or no-extractor skip identically, so those still collapse to one line."""
    seen: dict[tuple, Skip] = {}
    for s in skips:
        seen.setdefault((s.part, s.file, s.reason, s.line, s.detail), s)
    return [s.to_dict() for _, s in sorted(seen.items())]


def _join(sites: list[Site]) -> list[Edge]:
    buckets: dict[tuple[str, str, str], Edge] = {}
    for s in sites:
        key = edge_key(s)
        edge = buckets.get(key)
        if edge is None:
            edge = buckets[key] = Edge(kind=key[0], method=key[1], canonical=key[2])
        (edge.producers if s.role == "produces" else edge.consumers).append(s)
    # The literal backstop is context-free about transports, so it re-finds a seam a real extractor
    # already resolved (e.g. an event name that is ALSO a shared string literal). Once a non-literal
    # extractor has matched a canonical, the literal duplicate adds no information and only inflates
    # the least trustworthy kind — drop it. An unmatched (orphan/unused) non-literal edge does NOT
    # count as covering: the literal co-occurrence is still the only evidence in that case.
    covered = {e.canonical for e in buckets.values() if e.kind != "literal" and e.state == "matched"}
    # An edge whose ends are all in ONE part is internal to that part and is the component layer's
    # business, not this one's.
    out = []
    for edge in buckets.values():
        if edge.kind == "literal" and edge.canonical in covered:
            continue
        if len({s.part for s in [*edge.producers, *edge.consumers]}) > 1 or edge.state != "matched":
            out.append(edge)
    return sorted(out, key=lambda e: (e.kind, e.canonical, e.method))


def scan(parts: dict[str, str | Path], *, artisan=None,
         build_dirs: dict[str, list[str]] | None = None,
         orientation: dict[str, Orientation] | None = None) -> dict:
    """`artisan` is an optional callable `(root: Path) -> str | None` returning
    `php artisan route:list --json` output. It is not wired to any user-facing control: running it
    BOOTS the user's Laravel application, and a scan is a read. A diagnostic run that judges the
    command worth running runs it through `shell` like any other command, under the same approval
    policy as everything else. Left out, routes come from regex file parsing and say so with
    parsed=False — honest under-reporting.

    `build_dirs` is a caller-supplied per-part override, keyed by part name — the floor is the
    shared SKIP_DIRS set; leaving it out (or leaving `orientation` out too) is exactly today's
    behaviour. `orientation` is what each repository turned out to be: its own build_dirs are
    merged into `build_dirs` (see `_effective_build_dirs`), its path_prefixes reach extract_php,
    and its own_hosts reach extract_http. A missing orientation, or a part with none, leaves that
    part's extractors reading exactly as they did before this parameter existed."""
    effective_build_dirs = _effective_build_dirs(parts, build_dirs, orientation)
    skips: list[Skip] = []
    edges = _join(_sites(parts, artisan=artisan, skipped=skips,
                        build_dirs=effective_build_dirs, orientation=orientation))
    counts: dict[str, int] = defaultdict(int)
    for e in edges:
        counts[e.state] += 1
        counts[f"confidence:{e.confidence}"] += 1
    skipped = _dedup_skips(skips)
    counts["skipped"] = len(skipped)
    return {"edges": [e.to_dict() for e in edges],
            "unchecked": _unchecked(parts, effective_build_dirs),
            # Files and constructs the scan could not read. Without this an "orphan-consumer" is
            # indistinguishable from a producer that was never opened, and proposals() says
            # "no producer was recovered in any part" about a file nobody read.
            "skipped": skipped,
            "parts": sorted(parts),
            "counts": dict(counts),
            # Which parts actually had an orientation to read from — visible so the UI (and this
            # test suite) can tell "we knew nothing extra about this repository" apart from "we
            # knew something and it changed nothing," instead of the two looking identical.
            "oriented": sorted(p for p in parts if (orientation or {}).get(p))}


def _pid(*parts: str) -> str:
    return "integration-" + hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:10]


#: A path whose FIRST segment is a domain name — the shape `extract_http` produces for an absolute
#: URL when no orientation says whose host it is. Deliberately narrower than
#: `is_plausible_host`, which answers "could this be a hostname at all" and says yes to `api` and
#: `jobs`: every route path would qualify. A domain here needs a dot and a letters-only last label,
#: so `valuebase.io` and `feed-proxy.danskespil.dk` qualify while `api`, `jobs` and `v1.0` do not.
#: Known trade: a route literally named `/manifest.json` also qualifies and would stop being
#: reported as an orphan consumer. Accepted — one speculative finding suppressed against five
#: confirmed false ones removed, and a bare file at the root of a path is not a seam anyone calls.
_DOMAIN_SEGMENT = re.compile(r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}$")


def _looks_like_a_domain(canonical: str) -> bool:
    return bool(_DOMAIN_SEGMENT.match(canonical.lstrip("/").split("/")[0]))


def proposals(result: dict) -> list[Proposal]:
    """One proposal per edge that says something actionable. A matched edge is not a problem, so it
    produces nothing — the map is the artifact there, not a to-do.

    A Proposal built here must be distinguishable by ProposalStore's dedup key
    (source["tool"/"rule_id"/"file"/"line"]) — that is what lets a dismissed finding stay dismissed
    across a re-scan instead of the whole category colliding onto one key. `_pid` already gives each
    edge a stable id, so `source["rule_id"]` reuses it rather than inventing a second identity."""
    out: list[Proposal] = []
    # "no producer was recovered" is only honest if everything was read. When the scan went blind
    # anywhere, every orphan-consumer rationale has to say so — the producer may simply be in a file
    # nobody opened.
    blind = len(result.get("skipped") or [])
    caveat = (f" The scan could not read {blind} file(s) or construct(s) in this solution, so a "
              f"producer may exist in one of them." if blind else "")
    for e in result.get("edges", []):
        # An external edge is consumer-only by construction — the producer is somebody else's
        # server, never something this solution could have exposed — so it always lands in
        # orphan-consumer state. Without this exclusion every third-party API call would read as
        # "used, but nothing was found to serve it": the exact false advisory orientation exists to
        # remove, reappearing under a new label. The edge itself stays in `result["edges"]` — it is
        # real evidence of a call this repository makes, just not a seam of this solution.
        if e["kind"] == "external":
            continue
        # The same fact, arriving without an orientation to label it. With no `own_hosts` claim for
        # a part, `extract_http` keeps its pre-orientation reading and embeds the host in the path:
        # `https://valuebase.io/api/preroll` becomes the canonical `/valuebase.io/api/preroll`. No
        # producer can ever match that — producers are internal route paths, and none begins with
        # somebody's domain — so the edge always lands in orphan-consumer, where "nothing was found
        # to serve it" is true by construction and means nothing. On a real solution these were 5 of
        # the 18 surviving findings and 0 of them had ever matched: every one a third-party API the
        # solution simply calls.
        if e["state"] == "orphan-consumer" and _looks_like_a_domain(e["canonical"]):
            continue
        # An unused producer is NOT a finding, and never was. It says one thing: no OTHER part in
        # this solution consumes it. Glyph sees only the repositories it was handed, and a surface's
        # real consumers are routinely outside them — a mobile app, a customer's integration, a cron
        # job, or a browser running the compiled bundles this scan skips for size. On a real
        # four-repo solution this branch produced 432 findings, every one of them carrying "confirm
        # it is dead and remove it" at low risk, over live routes and live database columns.
        #
        # It was also the weakest claim in the file: it asserted "no other part was found to use it"
        # while the identical situation one branch below carried a caveat saying the scan may not
        # have read the producer's file. The direction with LESS evidence made the stronger claim.
        #
        # The edge stays in `result["edges"]` and the map shows it as inventory. Only the to-do goes.
        if e["state"] == "orphan-consumer":
            where = e["consumers"][0]
            title = f"{e['canonical']} is used but nothing was found to serve it"
            rationale = (f"{where['part']} calls it at {where['file']}:{where['line']} and no producer "
                         f"was recovered in any part.{caveat}")
            change = ("Check for a wrong path or a removed producer — or add the extractor this "
                      "transport needs, since an unparsed producer looks exactly like a missing one.")
        else:
            continue
        pid = _pid(e["kind"], e["method"], e["canonical"])
        out.append(Proposal(id=pid, found_by="scanner", category=CATEGORY,
                            area=e["kind"], title=title, rationale=rationale,
                            planned_change=change, tier=TIER,
                            source={"edge": e["canonical"], "kind": e["kind"], "rule_id": pid},
                            est_risk="low", part=str(where.get("part") or "")))
    return out
