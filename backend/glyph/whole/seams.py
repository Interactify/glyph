"""A change is proven by a test that crosses the seam it changed (docs/harness.md Ring 2).

A seam test is declared in the part's OWN repository, `.glyph/seams/*.yaml`, in a closed vocabulary
like `journeys/model.py`: `name`, `seam` (`"<METHOD> <path>"`, `"event <name>"` or `"table <name>"`),
`run` (a command, run in the root of the part that holds the file) and an optional `timeout`. Anything
else is a problem, and that file contributes no test — a half-read test is a green run over the half
that survived.

THE CONTRACT a seam test is written against (`CONTRACT`): Glyph runs it with `GLYPH_PRODUCER_URL`
set to the address the producing part printed for itself in THIS run, and `GLYPH_URLS` to every
part's address as JSON. A test that hard-codes an address instead measures whatever answers there —
often the person's own dev server — and can never be proven to cross.

A test COUNTS only when it passes with everything up and fails with its producer stopped
(`crosses`). One that passes either way (`not_crossing`) proves nothing about the seam; one that fails
with everything up is `red`; one that could not be run both ways is `not_measured` — and none of the
last three is ever read as a pass.

The stated limit: crossing proves the test depends on the PRODUCER PART. That it exercises that route
is shown only when the producer's own output gained a line naming it while the test ran
(`seen_in_producer_output`), reported as stronger evidence and never required. A seam a change REMOVED
is seen only by the base-state scan of `glyph.whole.order`.
"""
from __future__ import annotations

import asyncio
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from glyph.knowledge.integrations import canon_path

KEYS = ("name", "seam", "run", "timeout")
#: What every "write a seam test" instruction and the tool's description say about the environment.
CONTRACT = ("Glyph runs it with $GLYPH_PRODUCER_URL set to the address the producing repository "
            "printed in this run (and $GLYPH_URLS to every repository's address, as JSON): read the "
            "producer's address from $GLYPH_PRODUCER_URL, never hard-code one, and exit non-zero "
            "when the seam does not answer as expected")
REQUIRED = ("name", "seam", "run")
DEFAULT_TIMEOUT = 60.0
MAX_TIMEOUT = 600.0
OUTPUT_LIMIT = 1200
_HTTP = re.compile(r"^\s*(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(\S+)\s*$", re.I)
_NAMED = re.compile(r"^\s*(event|table)\s+(\S+)\s*$", re.I)


@dataclass
class SeamTest:
    part: str
    file: str             # part-relative, e.g. .glyph/seams/jobs.yaml
    name: str
    kind: str             # "http" | "event" | "table"
    method: str           # http only
    canonical: str
    run: str
    timeout: float = DEFAULT_TIMEOUT
    root: str = ""        # where `run` runs: the root of the part that holds the file

    @property
    def seam(self) -> str:
        return seam_label(self.kind, self.method, self.canonical)

    def key(self) -> tuple[str, str, str]:
        return (self.kind, self.method.upper(), self.canonical)

    def to_dict(self) -> dict:
        return {**asdict(self), "seam": self.seam}


def seam_label(kind: str, method: str, canonical: str) -> str:
    return f"{method.upper()} {canonical}" if kind == "http" else f"{kind} {canonical}"


def parse_seam(raw) -> tuple[str, str, str] | None:
    """`(kind, method, canonical)`, or None when the text is not a seam."""
    text = str(raw or "")
    m = _HTTP.match(text)
    if m:
        return "http", m.group(1).upper(), canon_path(m.group(2))
    m = _NAMED.match(text)
    if m:
        return m.group(1).lower(), "", m.group(2)
    return None


def _timeout(raw) -> tuple[float, str]:
    if raw is None:
        return DEFAULT_TIMEOUT, ""
    from glyph.journeys.model import _duration
    secs, problem = _duration(raw)
    if problem:
        return 0.0, problem
    if secs <= 0:
        return 0.0, f"{raw!r} is not a positive duration"
    return min(secs, MAX_TIMEOUT), ""


def load_seam_tests(roots: dict[str, str]) -> tuple[list[SeamTest], list[str]]:
    """Every seam test declared in every part, and every problem, one sentence each."""
    import yaml
    tests: list[SeamTest] = []
    problems: list[str] = []
    for part, root in roots.items():
        if not str(root or "").strip():
            continue
        d = Path(root) / ".glyph" / "seams"
        if not d.is_dir():
            continue
        for f in sorted([*d.glob("*.yaml"), *d.glob("*.yml")]):
            rel = f".glyph/seams/{f.name}"
            where = f"{part}/{rel}"
            try:
                data = yaml.safe_load(f.read_text(encoding="utf-8"))
            except Exception as e:
                first = (str(e).strip().splitlines() or [""])[0]
                problems.append(f"{where} cannot be read ({first}), so it declares no test.")
                continue
            if not isinstance(data, dict):
                problems.append(f"{where} is not a mapping of name, seam and run, so it declares "
                                "no test.")
                continue
            unknown = [str(k) for k in data if k not in KEYS]
            if unknown:
                problems.append(f"{where}: `{unknown[0]}` is not part of a seam test (it takes name, "
                                "seam, run, timeout), so it declares no test.")
                continue
            missing = [k for k in REQUIRED if not isinstance(data.get(k), str) or not data[k].strip()]
            if missing:
                problems.append(f"{where} has no `{missing[0]}`, so it declares no test.")
                continue
            seam = parse_seam(data["seam"])
            if seam is None:
                problems.append(f"{where}: {data['seam']!r} is not a seam (write \"GET /path\", "
                                "\"event name\" or \"table name\"), so it declares no test.")
                continue
            timeout, why = _timeout(data.get("timeout"))
            if why:
                problems.append(f"{where}: timeout {why}, so it declares no test.")
                continue
            kind, method, canonical = seam
            tests.append(SeamTest(part=part, file=rel, name=data["name"].strip(), kind=kind,
                                  method=method, canonical=canonical, run=data["run"].strip(),
                                  timeout=timeout, root=str(root)))
    return tests, problems


def _edge_key(edge: dict) -> tuple[str, str, str]:
    return (str(edge.get("kind") or ""), str(edge.get("method") or "").upper(),
            str(edge.get("canonical") or ""))


def changed_seams(scan: dict, span: dict) -> list[dict]:
    """The scan's edges with a producer or consumer site in a file the change touched."""
    touched = {(p, f) for p, s in (span or {}).items() for f in (getattr(s, "files", None) or [])}
    out = []
    for edge in (scan or {}).get("edges") or []:
        sites = [*(edge.get("producers") or []), *(edge.get("consumers") or [])]
        if any((s.get("part"), s.get("file")) in touched for s in sites):
            out.append(edge)
    return out


def producers_of(test: SeamTest, scan: dict) -> list[str]:
    parts: set[str] = set()
    for edge in (scan or {}).get("edges") or []:
        if _edge_key(edge) == test.key():
            parts |= {str(s.get("part")) for s in edge.get("producers") or []}
    return sorted(parts)


@dataclass
class SeamResult:
    test: SeamTest
    verdict: str                          # "crosses" | "not_crossing" | "red" | "not_measured"
    producer: str = ""
    output: str = ""
    seen_in_producer_output: bool = False
    reason: str = ""

    def to_dict(self) -> dict:
        return {"test": self.test.to_dict(), "seam": self.test.seam, "verdict": self.verdict,
                "producer": self.producer, "output": self.output,
                "seen_in_producer_output": self.seen_in_producer_output, "reason": self.reason}


def _literal(test: SeamTest) -> re.Pattern:
    """The seam as it would appear in the producer's own output — params as wildcards."""
    parts = [re.escape(p) for p in test.canonical.split("{}")]
    return re.compile(r"[^/\s\"']+".join(parts), re.I)


def _shaped(text: str) -> str:
    from glyph.tools.captured import shape_tail
    return shape_tail(text or "", limit=OUTPUT_LIMIT, line_cap=300)[-OUTPUT_LIMIT:]


async def run_one(test: SeamTest, env: dict[str, str]) -> tuple[bool | None, str]:
    """(passed, output). None when it ran out of time. The command is its own process group, reaped
    on every way out (`run_shell_captured`)."""
    from glyph.tools.captured import run_shell_captured
    try:
        async with asyncio.timeout(test.timeout):
            code, out = await run_shell_captured(test.run, cwd=test.root or None, env=env)
    except asyncio.TimeoutError:
        return None, f"did not finish within {test.timeout:g}s"
    return code == 0, out


def _env(urls: dict[str, str], producer: str) -> dict[str, str]:
    return {"GLYPH_PRODUCER_URL": urls.get(producer, ""), "GLYPH_URLS": json.dumps(urls)}


def _record(gaps, result: SeamResult) -> None:
    if gaps is None:
        return
    seam, src = result.test.seam, "whole_system"
    if result.verdict == "not_crossing":
        gaps.record("seam_test_not_crossing", part=result.producer, subject=seam,
                    evidence=result.output, source=src)
    elif result.verdict == "crosses":
        gaps.resolve("seam_test_not_crossing", part=result.producer, subject=seam, source=src)
        gaps.resolve("seam_producer_unknown", subject=seam, source=src)
        gaps.resolve("seam_untested", subject=seam, source=src)


async def run_seam_tests(run, tests: list[SeamTest], scan: dict, *, gaps=None) -> list[SeamResult]:
    """Every test, grouped by its producer so each producer is stopped and restarted once."""
    results: list[SeamResult] = []
    groups: dict[str, list[SeamTest]] = {}
    for t in tests:
        producers = producers_of(t, scan)
        if len(producers) != 1:
            why = ("no part is seen producing it" if not producers else
                   f"{len(producers)} parts produce it ({', '.join(producers)}), so stopping one "
                   "proves nothing")
            r = SeamResult(t, "not_measured", reason=why)
            if not producers and gaps is not None:
                gaps.record("seam_producer_unknown", subject=t.seam, evidence=f"declared in "
                            f"{t.part}/{t.file}", source="whole_system")
            results.append(r)
            continue
        groups.setdefault(producers[0], []).append(t)
    for producer, group in groups.items():
        urls = run.urls()
        if producer not in urls:
            state = "is not running" if producer not in {r.part for r in run.services
                                                         if r.state == "ready"} \
                else "printed no address"
            for t in group:
                results.append(SeamResult(t, "not_measured", producer=producer,
                                          reason=f"the producer {producer} {state}"))
            continue
        env = _env(urls, producer)
        passed: list[SeamResult] = []
        for t in group:
            marks = run.log_marks(producer)
            ok, out = await run_one(t, env)
            gained = run.log_since(marks)
            seen = bool(_literal(t).search(gained))
            if ok:
                # Not a verdict yet: it passed with everything up, and only the run without its
                # producer can say whether it crosses. Until that run happens it is not measured.
                r = SeamResult(t, "not_measured", producer=producer, output=_shaped(out),
                               seen_in_producer_output=seen,
                               reason=f"the run with {producer} stopped did not happen")
                passed.append(r)
            else:
                r = SeamResult(t, "red", producer=producer, output=_shaped(out),
                               seen_in_producer_output=seen,
                               reason="fails with everything up" if ok is False else out)
            results.append(r)
        if not passed:
            continue
        # Stopped and started again once per producer. Not in a `finally`: a cancelled check must
        # not start anything on its way out — `whole_system` stops the whole run instead.
        await run.stop_part(producer)
        for r in passed:
            ok, out = await run_one(r.test, env)
            if ok:
                r.verdict = "not_crossing"
                r.reason = (f"passes with {producer} stopped, so it does not depend on {producer}: "
                            + CONTRACT[0].lower() + CONTRACT[1:])
                r.output = _shaped(out)
            else:
                r.verdict = "crosses"
                r.reason = f"fails with {producer} stopped" + (
                    " (it did not finish)" if ok is None else "")
        await run.restart_part(producer)
    order = {id(t): i for i, t in enumerate(tests)}
    results.sort(key=lambda r: order.get(id(r.test), 0))
    for r in results:
        _record(gaps, r)
    return results


def untested_changes(changed: list[dict], tests: list[SeamTest]) -> list[dict]:
    """Changed seams no declared test covers, each with where to write one — built by code."""
    covered = {t.key() for t in tests}
    out = []
    for edge in changed:
        key = _edge_key(edge)
        if key in covered:
            continue
        label = seam_label(*key)
        producers = sorted({str(s.get("part")) for s in edge.get("producers") or []})
        consumers = sorted({str(s.get("part")) for s in edge.get("consumers") or []})
        home = consumers[0] if consumers else (producers[0] if producers else "")
        role = "it consumes it" if consumers else "it produces it"
        stopped = " and ".join(producers) if producers else "its producer"
        instruction = (f"No test crosses {label}. Write one in {home} ({role}) and declare it in "
                       f"{home}/.glyph/seams/<name>.yaml with name, seam and run. {CONTRACT}. It "
                       f"counts once it fails with {stopped} stopped.")
        out.append({"seam": label, "producers": producers, "consumers": consumers,
                    "write_in": home, "instruction": instruction})
    return out


def verdict_line(results: list[SeamResult], untested: list[dict]) -> str:
    """One line, built from the results: every seam, what crossed it and on what evidence."""
    by_seam: dict[str, list[SeamResult]] = {}
    for r in results:
        by_seam.setdefault(r.test.seam, []).append(r)
    bits = []
    for seam, rs in by_seam.items():
        phrases = []
        for r in rs:
            if r.verdict == "crosses":
                extra = f"; the request is in {r.producer}'s output" if r.seen_in_producer_output else ""
                phrases.append(f"crossed by '{r.test.name}' (fails without {r.producer}{extra})")
            elif r.verdict == "not_crossing":
                phrases.append(f"'{r.test.name}' passes without {r.producer}, so it proves nothing")
            elif r.verdict == "red":
                last = [ln for ln in (r.output or "").splitlines() if ln.strip()]
                phrases.append(f"'{r.test.name}' fails with everything up"
                               + (f" — {last[-1].strip()}" if last else ""))
            else:
                phrases.append(f"'{r.test.name}' not measured — {r.reason}")
        bits.append(f"{seam}: " + "; ".join(phrases) + ".")
    for u in untested:
        bits.append(f"{u['seam']}: no test crosses it.")
    return " ".join(bits) if bits else "No seam tests are declared and no changed seam was found."
