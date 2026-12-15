"""The one tool a diagnostic run writes with.

It takes ONE claim, re-runs the whole scan itself, and returns the delta — so the measurement is a
consequence of writing rather than a separate step the agent may skip, and the number stored is the
one code computed, never the one the model typed. Writes are incremental, so a run that dies at step
29 keeps what it verified.

Deliberately NOT in `builtin/`: `builtin_tools()` is the table `build_registry` walks, and
`build_registry` takes only a DENY set — an ordinary chat session has no deny set at all, so a tool
in that table could never be kept out of chat. This one is registered onto a `kind="diagnose"` run's
registry and nowhere else.

Unwired, it refuses. Fail-closed matters more than usual here: the attributes below name which part
it may write and which directory confines its evidence."""
from __future__ import annotations

import asyncio
from typing import Literal

from pydantic import BaseModel, Field

from glyph.tools.base import Tool

#: How many newly-matched seams come back with file:line. Enough to see what the claim did; not
#: enough to flood the context of a run whose whole point is a small durable record.
_MAX_NEW = 20

_COUNT_KEYS = ("matched", "orphan-consumer", "unused-producer", "skipped")


class SaveOrientationArgs(BaseModel):
    claim: Literal["path_prefix", "build_dir", "own_host", "note"] = Field(
        ..., description="Which single fact you are recording. One claim per call.")
    files: str = Field(default="", description=(
        "path_prefix only: a glob over part-relative paths, e.g. 'routes/api*.php'."))
    prefix: str = Field(default="", description=(
        "path_prefix only: the URL prefix the framework serves those declarations under, e.g. '/api'."))
    value: str = Field(default="", description=(
        "build_dir or own_host only: the one directory name, or the one host."))
    note: str = Field(default="", description=(
        "note only: a sentence about this repository that a human should read."))
    evidence: list[str] = Field(default_factory=list, description=(
        "Part-relative paths of the files you read this claim out of. Required for every claim "
        "except 'note'. A path that cannot be read is refused."))
    complete: bool = Field(default=False, description=(
        "True only on your LAST call, when you have nothing further to record for this part."))


class SaveOrientationTool(Tool):
    name = "save_orientation"
    description = (
        "Record ONE thing you have worked out about this repository, with the file you read it out "
        "of. Re-runs the whole cross-repository scan itself and hands you back the measured "
        "before/after, so what gets stored is what the code computed. Call it once per claim, as "
        "soon as you have verified one — the record is kept even if you are stopped. Set "
        "complete=true on your last call and only then.")
    args_model = SaveOrientationArgs

    def __init__(self):
        # Every one of these is set per run by the engine. Unset → refuse.
        self.project_dir = ""                    # Glyph's own project data dir (orientation.json)
        self.project_id = ""
        self.part = ""                           # the ONE part this run may write
        self.root = ""                           # that part's checkout — the evidence boundary
        self.parts: dict[str, str] = {}          # every part name → root, for the re-scan
        self.broadcast = None                    # so the panel updates in place (§1.7)
        #: ((orientation.json content hash, project_dir, sorted self.parts items), scan result) —
        #: the previous call's AFTER becomes this call's BEFORE, so only the first call in a run
        #: pays for two full walks. Keyed on the orientation file's hash so a hand-edit between
        #: calls invalidates it, and on project_dir + parts so a `Tool` instance an engine reuses
        #: across two different runs never has one run's AFTER mistaken for another's BEFORE just
        #: because orientation.json happened not to change in between.
        #:
        #: What the key does NOT cover: the CONTENT of the repository trees under self.parts. Between
        #: two calls the agent takes full turns with `shell`/`files` — a file it edits under a part
        #: root without touching orientation.json moves the next claim's measured delta silently.
        #: Hashing every tree on every call would cost as much as the scan itself, defeating the
        #: point of caching, so this window is left open rather than closed at that price: the BEFORE
        #: reused here is guaranteed correct only with respect to orientation.json.
        self._prev: tuple[tuple, dict] | None = None

    def _refuse(self, reason: str) -> dict:
        """Refuse, and put it in the feed on the way out.

        §1.2 and §1.3 build no permission gate for this kind of run, and the whole argument for not
        building one is that the user can watch it happen — "the answer is the live feed, not a
        gate". Every refusal below used to reach the model and nobody else, because `log()` was the
        last statement of `run` and each of them returns before it. `tool_call_start` narrates the
        ATTEMPT, so the feed read as though every attempt had landed. The two that matter most are
        the two a watcher would most want to see: a human's declared orientation being left alone,
        and a claim refused because the file behind it could not be read.

        `kind="refused"` rather than "error": nothing has gone wrong with the run, and the model is
        free to try something else. ActivityFeed colours by kind, so it is distinguishable from
        progress on screen rather than only in the payload.

        Guarded on `project_id` because the unwired case has none — an unwired tool has no run to
        narrate into, and logging under "" would seed a buffer keyed to no project."""
        if self.project_id:
            from glyph.improve.diagnose import log
            log(self.project_id, f"{self.part or 'orientation'}: refused — {reason}",
                kind="refused", broadcast=self.broadcast)
        return {"ok": False, "error": reason}

    def _claim_error(self, args: SaveOrientationArgs) -> str:
        if args.claim == "path_prefix":
            if not args.files.strip() or not args.prefix.strip():
                return "a path_prefix claim needs both `files` (a glob) and `prefix`"
        elif args.claim in ("build_dir", "own_host"):
            if not args.value.strip():
                return f"a {args.claim} claim needs `value` — one directory name, or one host"
        elif args.claim == "note":
            if not args.note.strip():
                return "a note claim needs `note`"
        if args.claim != "note" and not [p for p in args.evidence if str(p or "").strip()]:
            return ("a claim with no file behind it cannot be checked — give `evidence`: the "
                    "part-relative path of the file you read it out of")
        return ""

    def _scan(self, orientation: dict) -> dict:
        from glyph.improve.integration_scan import scan
        return scan(dict(self.parts), orientation=orientation)

    @staticmethod
    def _counts(result: dict) -> dict:
        counts = result.get("counts") or {}
        return {k: int(counts.get(k, 0)) for k in _COUNT_KEYS}

    @staticmethod
    def _matched(result: dict) -> dict:
        return {(e["kind"], e.get("method", ""), e["canonical"]): e
                for e in (result.get("edges") or []) if e.get("state") == "matched"}

    async def run(self, args: SaveOrientationArgs) -> dict:
        from glyph.improve.diagnose import log, publish_scan
        from glyph.knowledge.orientation import (Orientation, OrientationStore, confine_evidence,
                                                 sha_of)

        if not (self.part and self.root and self.parts and self.project_dir):
            return self._refuse("save_orientation is not available in this context")
        err = self._claim_error(args)
        if err:
            return self._refuse(err)

        # `require_readable`: sha_of returns "" for anything it cannot read and stale_evidence treats
        # "" as stale, so a derived orientation resting on an unreadable file would be unexplained
        # forever and its part re-diagnosed on every scan. Refuse, and name the path.
        evidence, err = confine_evidence(self.root, args.evidence, require_readable=True)
        if err:
            return self._refuse(err)

        store = OrientationStore(self.project_dir)
        current = store.load()
        existing = current.get(self.part)
        # A human's row is a decision, not a draft: source="derived" is set only by this tool, so
        # anything else means a person spoke for this part. Refuse before paying for a scan at all —
        # not merge-and-relabel, which would also flip a finished declaration's `complete` back to
        # False and put it right back in Task 7's re-diagnose queue.
        if existing is not None and existing.source != "derived":
            return self._refuse(
                f"{self.part}'s orientation was declared by a human, not derived, and is never "
                "overwritten by a diagnostic run — its own conclusion is not wanted here. If it "
                "needs to change, a human edits it directly.")

        cache_key = (sha_of(store.path), self.project_dir, tuple(sorted(self.parts.items())))
        if self._prev is not None and self._prev[0] == cache_key:
            before = self._prev[1]
        else:
            before = await asyncio.to_thread(self._scan, current)

        o = existing or Orientation(part=self.part)
        prefixes = list(o.path_prefixes)
        build_dirs = list(o.build_dirs)
        own_hosts = list(o.own_hosts)
        note = o.note
        if args.claim == "path_prefix":
            rule = {"files": args.files.strip(), "prefix": args.prefix.strip()}
            if rule not in prefixes:
                prefixes.append(rule)
        elif args.claim == "build_dir":
            if args.value.strip() not in build_dirs:
                build_dirs.append(args.value.strip())
        elif args.claim == "own_host":
            if args.value.strip() not in own_hosts:
                own_hosts.append(args.value.strip())
        else:
            note = (note + "\n" + args.note.strip()).strip() if note else args.note.strip()
        # Dedup by path, but a re-cited path must win with its FRESH hash: keeping the old Evidence
        # here would leave the row permanently stale after the file it rests on changes, so a part
        # re-diagnosed BECAUSE its evidence went stale could never be marked explained again.
        by_path = {e.path: e for e in o.evidence}
        by_path.update({e.path: e for e in evidence})
        merged = list(by_path.values())

        # source="derived" is set HERE and only here: this is the one writer that has actually
        # measured what it is recording. `complete` is the run's own statement that it is finished —
        # nothing infers it, because inferring it would silence a part nobody explained.
        store.save(Orientation(part=self.part, path_prefixes=prefixes, build_dirs=build_dirs,
                               own_hosts=own_hosts, evidence=merged, note=note,
                               source="derived", complete=bool(args.complete)))

        after = await asyncio.to_thread(self._scan, store.load())
        self._prev = ((sha_of(store.path), self.project_dir, tuple(sorted(self.parts.items()))),
                      after)
        publish_scan(self.project_dir, self.project_id, after, self.broadcast)

        before_counts, after_counts = self._counts(before), self._counts(after)
        delta = {k: after_counts[k] - before_counts[k] for k in _COUNT_KEYS}
        gained = self._matched(after).keys() - self._matched(before).keys()
        after_edges = self._matched(after)
        new = []
        for key in sorted(gained)[:_MAX_NEW]:
            e = after_edges[key]
            ends = " → ".join(
                f"{s['part']} {s['file']}:{s['line']}"
                for s in [*(e.get("producers") or []), *(e.get("consumers") or [])])
            new.append(f"{e['kind']} {e.get('method', '')} {e['canonical']} — {ends}".strip())

        out = {"ok": True, "part": self.part, "claim": args.claim, "complete": bool(args.complete),
               "before": before_counts, "after": after_counts, "delta": delta,
               "newly_matched": new, "newly_matched_total": len(gained)}
        if delta["matched"] <= 0 and args.claim in ("build_dir", "own_host"):
            # Measured, not assumed: adding a build_dir takes `skipped` DOWN (is_skipped filters
            # before any extractor opens the file), and any non-empty own_hosts list reclassifies
            # every unlisted host as external. Both make the numbers fall whether the claim is right
            # or wrong, so the count cannot be read as confirmation — the file behind it is all
            # there is. Say so rather than letting a quieter scan look like an improvement.
            out["hint"] = ("This claim did not make any new seam match. A claim whose only effect "
                           "is that the scanner sees LESS cannot be checked by the counts, because "
                           "seeing less always looks like an improvement — the file you cited is "
                           "the only thing standing behind it. It is already recorded: this tool "
                           "has no way to undo it, so if that file does not really name this as "
                           "build output / as one of our own hosts, only a human hand-editing "
                           "orientation.json can remove it. Be sure before your next claim like "
                           "this one.")
        log(self.project_id,
            f"{self.part}: recorded {args.claim} — matched {before_counts['matched']} → "
            f"{after_counts['matched']}",
            broadcast=self.broadcast)
        return out
