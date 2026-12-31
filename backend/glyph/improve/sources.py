"""Deterministic finding sources for the verifiable tier. Each parser is PURE over a tool's raw
stdout → list[Finding]; unparseable/empty output yields []. run_scanners() runs the applicable tools
via an INJECTED async run_command(argv, cwd)->stdout, so it is testable without real subprocesses."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from glyph.knowledge.improve import Finding

#: A project that does not compile is the most important thing a scan can tell you, so it is a
#: category of its own rather than a lint nit — and it is what makes every other fix gate-able.
BUILD_CATEGORY = "build"

_BANDIT_SEV = {"LOW": "low", "MEDIUM": "med", "HIGH": "high"}
_AUDIT_SEV = {"low": "low", "moderate": "med", "high": "high", "critical": "high", "info": "low"}
#: For picking the most severe advisory when one package has several.
_SEV_RANK = {"info": 0, "low": 1, "moderate": 2, "high": 3, "critical": 4}


def _rel(path: str, root: str) -> str:
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except (ValueError, OSError):
        return path


def parse_ruff(stdout: str, root: str) -> list[Finding]:
    try:
        rows = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return []
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        loc = r.get("location") or {}
        out.append(Finding(category="bugfix", tool="ruff", rule_id=str(r.get("code") or ""),
                           file=_rel(r.get("filename") or "", root), line=loc.get("row"),
                           message=str(r.get("message") or ""), severity="low"))
    return out


def parse_bandit(stdout: str, root: str) -> list[Finding]:
    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return []
    out = []
    for r in data.get("results", []) if isinstance(data, dict) else []:
        if not isinstance(r, dict):
            continue
        out.append(Finding(category="security", tool="bandit", rule_id=str(r.get("test_id") or ""),
                           file=_rel(r.get("filename") or "", root), line=r.get("line_number"),
                           message=str(r.get("issue_text") or ""),
                           severity=_BANDIT_SEV.get(str(r.get("issue_severity")).upper(), "med")))
    return out


def parse_npm_audit(stdout: str) -> list[Finding]:
    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return []
    out = []
    vulns = (data or {}).get("vulnerabilities", {}) if isinstance(data, dict) else {}
    if not isinstance(vulns, dict):
        vulns = {}
    for name, v in vulns.items():
        if not isinstance(v, dict):
            continue
        via = v.get("via", [])
        title = next((x.get("title") for x in via if isinstance(x, dict) and x.get("title")), name)
        meta: dict = {}
        url = next((x.get("url") for x in via if isinstance(x, dict) and x.get("url")), "")
        if url:
            meta["advisory_urls"] = [str(url)]
        if v.get("range"):
            meta["vulnerable_versions"] = str(v["range"])
        nodes = [str(n) for n in (v.get("nodes") or []) if n]
        if nodes:
            meta["dep_paths"] = nodes[:5]
        if isinstance(v.get("fixAvailable"), bool):
            meta["fix_available"] = v["fixAvailable"]
        out.append(Finding(category="dependencies", tool="npm-audit", rule_id=str(name),
                           file="", line=None, message=str(title),
                           severity=_AUDIT_SEV.get(str(v.get("severity")).lower(), "med"),
                           meta=meta))
    return out


def _parse_npm_audit_result(stdout: str) -> list[Finding]:
    """Parse npm's result, rejecting envelopes that do not describe an audit at all.

    The public parser deliberately keeps its total, list-returning behaviour for callers that just
    want findings.  The scanner path needs a stronger contract: an empty response, malformed JSON,
    or an error object is not evidence that the project has no vulnerabilities.  Raising here lets
    both scan() variants distinguish that case from a valid response with an empty vulnerabilities
    mapping.
    """
    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError("npm audit returned unreadable JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("npm audit returned no readable audit result")
    vulnerabilities = data.get("vulnerabilities")
    if (not isinstance(vulnerabilities, dict)
            or any(not isinstance(v, dict) for v in vulnerabilities.values())):
        raise ValueError("npm audit returned no readable vulnerabilities result")
    return parse_npm_audit(stdout)


_MIN_VERSION = re.compile(r">=\s*(\d+(?:\.\d+)*)")


def _version_key(spec: str) -> tuple:
    """Sort key for a `>=X.Y.Z` requirement, so the STRICTEST of several can be picked. Anything not
    of that shape sorts lowest, which only ever lets a stricter sibling win — never the reverse."""
    m = _MIN_VERSION.search(spec or "")
    return tuple(int(p) for p in m.group(1).split(".")) if m else ()


def _parents_of(path: str, pkg: str) -> str:
    """The chain that pulls `pkg` in, without `pkg` itself and without the "." root marker. Handles
    both shapes: ". > sharp@0.32.6 > tar-fs@3.0.8" and "node_modules/sharp/node_modules/tar-fs"."""
    if not path:
        return ""
    hops = ([h.strip() for h in path.split(">")] if ">" in path
            else [h.strip("/") for h in path.split("node_modules/")])
    hops = [h for h in hops if h and h != "."]
    if hops and hops[-1].split("@")[0] == pkg:
        hops = hops[:-1]
    return " > ".join(hops)


def _advisories_meta(advs: list[dict]) -> dict:
    """Everything a person needs about ONE vulnerable package, across ALL of its advisories.

    A package is routinely vulnerable more than once. tar-fs came back FOUR times in one repo: two
    advisories, each hitting two separately-installed copies — 2.1.2 pulled in via
    `sharp > prebuild-install`, and 3.0.8 pulled in by `sharp` directly. Keeping only the first meant
    the issue asked for a quarter of the job, and the gate then judged the fix against all of it.

    `affected` is the actionable unit: one entry per INSTALLED version, carrying the strictest
    requirement any advisory makes of it and the chain that pulls it in — because that is one
    override each."""
    cves, ghsas, urls, paths = set(), set(), [], []
    by_version: dict[str, dict] = {}
    for adv in advs:
        module = str(adv.get("module_name") or "")
        cves.update(str(c) for c in (adv.get("cves") or []) if c)
        if adv.get("github_advisory_id"):
            ghsas.add(str(adv["github_advisory_id"]))
        if adv.get("url") and str(adv["url"]) not in urls:
            urls.append(str(adv["url"]))
        needs = str(adv.get("patched_versions") or "")
        for fnd in adv.get("findings") or []:
            if not isinstance(fnd, dict):
                continue
            fnd_paths = [str(x) for x in (fnd.get("paths") or []) if x]
            for path in fnd_paths:
                if path not in paths:
                    paths.append(path)
            version = str(fnd.get("version") or "")
            if not version:
                continue
            slot = by_version.setdefault(version, {"installed": version, "needs": "", "vias": []})
            if needs and _version_key(needs) > _version_key(slot["needs"]):
                slot["needs"] = needs          # the looser requirement would leave it vulnerable
            for path in fnd_paths:
                # EVERY chain, not just the first. The same copy can arrive by more than one route,
                # and a scoped override covers one route only — which is how a fix that looked right
                # left the package still reported.
                chain = _parents_of(path, module)
                if chain and chain not in slot["vias"]:
                    slot["vias"].append(chain)

    meta: dict = {}
    if cves:
        meta["cves"] = sorted(cves)
    if ghsas:
        meta["ghsas"] = sorted(ghsas)
    if urls:
        meta["advisory_urls"] = urls[:4]
    for slot in by_version.values():
        slot["vias"].sort(key=lambda c: (c.count(">"), c))    # shortest chain = the most direct route
        slot["via"] = slot["vias"][0] if slot["vias"] else ""
    if by_version:
        meta["affected"] = [by_version[v] for v in sorted(by_version)]
    if paths:
        meta["dep_paths"] = paths[:5]
    return meta


def _advisories_findings(advisories: dict, tool: str) -> list[Finding]:
    """The nsp/npm-v6 advisories map ({id: {module_name, severity, title}}) → findings, one per
    vulnerable package (rule_id = module_name) so the gate's finding-gone re-scan is stable. Shared by
    pnpm and yarn (both emit this shape)."""
    grouped: dict[str, list[dict]] = {}
    for adv in advisories.values() if isinstance(advisories, dict) else []:
        if isinstance(adv, dict) and adv.get("module_name"):
            grouped.setdefault(str(adv["module_name"]), []).append(adv)
    out = []
    for module, advs in grouped.items():
        worst = max(advs, key=lambda a: _SEV_RANK.get(str(a.get("severity")).lower(), 0))
        out.append(Finding(category="dependencies", tool=tool, rule_id=module, file="", line=None,
                           message=str(worst.get("title") or module),
                           severity=_AUDIT_SEV.get(str(worst.get("severity")).lower(), "med"),
                           meta=_advisories_meta(advs)))
    return out


def parse_pnpm_audit(stdout: str) -> list[Finding]:
    """`pnpm audit --json` → {"advisories": {id: {...}}}."""
    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return []
    return _advisories_findings((data or {}).get("advisories", {}) if isinstance(data, dict) else {}, "pnpm-audit")


def parse_yarn_audit(stdout: str) -> list[Finding]:
    """Yarn audit comes in two shapes: berry emits a single {"advisories": {...}} object; classic (v1)
    emits newline-delimited events, one {"type":"auditAdvisory","data":{"advisory":{...}}} per vuln."""
    try:
        data = json.loads(stdout)
        if isinstance(data, dict) and isinstance(data.get("advisories"), dict):
            return _advisories_findings(data["advisories"], "yarn-audit")
    except (json.JSONDecodeError, TypeError):
        pass
    out, seen = [], set()
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(obj, dict) or obj.get("type") != "auditAdvisory":
            continue
        adv = ((obj.get("data") or {}).get("advisory")) or {}
        module = str(adv.get("module_name") or "")
        if not module or module in seen:
            continue
        seen.add(module)
        out.append(Finding(category="dependencies", tool="yarn-audit", rule_id=module, file="", line=None,
                           message=str(adv.get("title") or module),
                           severity=_AUDIT_SEV.get(str(adv.get("severity")).lower(), "med")))
    return out


def parse_pip_audit(stdout: str) -> list[Finding]:
    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return []
    deps = data.get("dependencies", data) if isinstance(data, dict) else data
    out = []
    for d in deps if isinstance(deps, list) else []:
        if not isinstance(d, dict):
            continue
        for vln in d.get("vulns", []) or []:
            if not isinstance(vln, dict):
                continue
            out.append(Finding(category="dependencies", tool="pip-audit",
                               rule_id=str(vln.get("id") or d.get("name")), file="", line=None,
                               message=str(vln.get("description") or "")[:200], severity="med"))
    return out


#: `path/to/file.tsx:14:36` (optionally leading "./") anywhere in a compiler's output.
_LOC = re.compile(r"\.?/?([\w.\-/\[\]@+]+\.[A-Za-z]\w*):(\d+)(?::\d+)?")
#: Lines a compiler uses to say what actually broke, in rough order of usefulness.
_ERR = re.compile(r"(?i)\b(type error|syntax error|error ts\d+|error\[|cannot find|failed to compile|"
                  r"module not found|is not assignable|error:)")


def _build_location(output: str, root: str) -> tuple[str, int | None]:
    """The first `file:line` in the output that actually resolves inside the project. Compiler output
    is full of path-shaped text — stack frames, node_modules, URLs, doc links — so a match is only
    trusted when the file is really there; otherwise the finding stays unlocated rather than wrong."""
    for m in _LOC.finditer(output or ""):
        rel, line = m.group(1), m.group(2)
        if rel.startswith("node_modules/"):     # real file, but not one anybody is going to edit
            continue
        if (Path(root) / rel).is_file():
            return rel, int(line)
    return "", None


def _build_message(output: str) -> str:
    """The most informative single line of a failing build — what a human would quote."""
    lines = [ln.strip() for ln in (output or "").splitlines() if ln.strip()]
    for ln in lines:
        if _ERR.search(ln) and not ln.lower().startswith("failed to compile"):
            return ln[:200]
    return (lines[-1] if lines else "the build failed")[:200]


def parse_build_failure(name: str, output: str, root: str) -> list[Finding]:
    """A failing build check → one Finding. PURE over the tool's output, like every other parser here.
    Empty output means the build is green, which is not a finding."""
    if not (output or "").strip():
        return []
    file, line = _build_location(output, root)
    return [Finding(category=BUILD_CATEGORY, tool="build", rule_id=name or "build",
                    file=file, line=line, message=_build_message(output), severity="high")]


async def default_build_probe(working_dir: str) -> list[Finding]:
    """Run the project's own build/typecheck/lint and report what failed. Imported lazily: execute.py
    imports run_scanners from here, so a module-level import would be circular."""
    from glyph.improve.execute import failing_build_checks
    out: list[Finding] = []
    for c in await failing_build_checks(working_dir):
        out.extend(parse_build_failure(c["name"], c["output"], working_dir))
    return out


@dataclass
class Scanner:
    category: str
    tool: str
    detect: Callable[[str], bool]
    command: list[str]
    parse: Callable[..., list[Finding]]
    needs_root: bool = True     # parser takes root= kwarg
    #: exit codes that mean "ran, and found something" (2 is ruff's, bandit's and pip-audit's own error)
    found_codes: frozenset[int] = frozenset({1})


def _read_scan(sc: Scanner, stdout: str, working_dir: str) -> list[Finding]:
    """The findings in one scanner's answer. Raises when the scanner did not answer: an unsuccessful
    exit counts only when its code means "found something" AND there are findings to show for it."""
    code = stdout.returncode if isinstance(stdout, CommandFailed) else 0
    if code and code not in sc.found_codes:
        raise ValueError(f"exited with status {code}, so nothing was checked")
    try:
        parsed = sc.parse(stdout, root=working_dir) if sc.needs_root else sc.parse(stdout)
    except Exception as exc:
        raise ValueError(f"produced nothing readable: {exc}") from exc
    if code and not parsed:
        raise ValueError(f"exited with status {code} and named no finding, so nothing was checked")
    for f in parsed:
        f.category = sc.category        # the scanner's category is authoritative (parse_ruff hardcodes bugfix)
    return parsed


def _has(working_dir: str, *names: str) -> bool:
    return any((Path(working_dir) / n).exists() for n in names)


SCANNERS: list[Scanner] = [
    Scanner("bugfix", "ruff", lambda wd: _has(wd, "pyproject.toml", "setup.py", "requirements.txt"),
            ["ruff", "check", ".", "--output-format=json"], parse_ruff),
    Scanner("security", "bandit", lambda wd: _has(wd, "pyproject.toml", "setup.py", "requirements.txt"),
            ["bandit", "-r", ".", "-f", "json", "-q"], parse_bandit),
    # Pick the package manager by its lockfile: run `npm audit` only when it's NOT a pnpm/yarn project
    # (npm audit misbehaves without package-lock.json), and `pnpm audit` for pnpm projects.
    Scanner("dependencies", "npm-audit",
            lambda wd: _has(wd, "package-lock.json", "package.json") and not _has(wd, "pnpm-lock.yaml", "yarn.lock"),
            ["npm", "audit", "--json"], lambda stdout, root=None: _parse_npm_audit_result(stdout)),
    Scanner("dependencies", "pnpm-audit", lambda wd: _has(wd, "pnpm-lock.yaml"),
            ["pnpm", "audit", "--json"], lambda stdout, root=None: parse_pnpm_audit(stdout)),
    Scanner("dependencies", "yarn-audit", lambda wd: _has(wd, "yarn.lock"),
            ["yarn", "audit", "--json"], lambda stdout, root=None: parse_yarn_audit(stdout),
            found_codes=frozenset(range(1, 32))),      # classic yarn adds up the severities it found
    Scanner("dependencies", "pip-audit", lambda wd: _has(wd, "requirements.txt", "pyproject.toml"),
            ["pip-audit", "--format=json"], lambda stdout, root=None: parse_pip_audit(stdout)),
    # performance = ruff's PERF ruleset (perflint) — concrete, deterministic perf anti-patterns.
    # Uses parse_ruff (same JSON shape); run_scanners stamps the "performance" category on the results.
    Scanner("performance", "ruff-perf", lambda wd: _has(wd, "pyproject.toml", "setup.py", "requirements.txt"),
            ["ruff", "check", ".", "--select", "PERF", "--output-format=json"], parse_ruff),
]


class CommandFailed(str):
    """Stdout from a command that exited unsuccessfully, retaining its exit status.

    This is a string subclass so existing callers that only consume stdout see the same value as
    before.  Scanner code can recognise the marker and must not interpret its output as a clean scan;
    linters and audits also exit unsuccessfully when they FIND something (`Scanner.found_codes`).
    """

    def __new__(cls, output: str, returncode: int):
        obj = super().__new__(cls, output)
        obj.returncode = returncode
        return obj


class TimedOut(str):
    """A command's stdout when the command was KILLED for exceeding its timeout, rather than
    finishing on its own.

    It subclasses `str` and is empty, so it is a drop-in for the `""` that `_run_command` used to
    return: falsy, equal to `""`, and every string operation works. That is deliberate and is what
    makes this safe — `_run_command` is shared by roughly forty call sites written against `-> str`,
    and none of them change behaviour. Only code that asks `isinstance(out, TimedOut)` sees the
    difference, which is exactly the one place that needs to: `scan()`, where a timeout must land in
    `failed` rather than being indistinguishable from a scanner that ran clean.

    An exception would have been the obvious alternative and is the wrong tool here: it would have
    forced every one of those callers to be audited and re-tested, and the last time this function's
    failure contract was changed wholesale for one caller's benefit, it silently broke the others.
    A widening return type costs nobody anything."""
    __slots__ = ()


@dataclass
class ScanRun:
    """What a scan found, AND which scanners actually produced that answer.

    The second half is not bookkeeping. Every scanner failure — the tool missing from PATH, the
    registry unreachable, a 120s timeout, an unparseable error envelope — is swallowed below and
    yields an empty list, which is byte-identical to "this project is clean". At SCAN time that is
    harmless: no findings, no proposals. At GATE time it is the opposite of harmless, because
    `evaluate_fix` reads the absence of a finding as proof the fix worked — so a vulnerability
    nobody touched gets certified, delivered, and reported as verified. Nothing could tell the two
    apart, so nothing did.

    A non-zero exit reaches this split as `CommandFailed` (above). It is a result when the code means
    "found something" and there are findings to show; otherwise it is `failed` too (`_read_scan`).

    A TIMEOUT reaches this split as `TimedOut` (above), which `scan()` maps to `failed`. It used
    not to: `_run_command` returned a bare `""`, only exceptions were routed, and a timed-out
    scanner landed in `ran` with zero findings — contradicting the sentence naming "a 120s timeout"
    above, and certifying fixes nothing had inspected."""
    findings: list[Finding] = field(default_factory=list)
    #: categories whose scanner detected this project AND completed
    ran: set = field(default_factory=set)
    #: category -> why its scanner produced nothing usable
    failed: dict = field(default_factory=dict)


async def scan(working_dir: str, categories: set[str],
               run_command: Callable[[list[str], str], Awaitable[str]],
               *, build_probe: Callable[[str], Awaitable[list[Finding]]] | None = None) -> ScanRun:
    """`run_scanners` with provenance — see ScanRun."""
    out = ScanRun()
    if BUILD_CATEGORY in categories:
        try:
            out.findings.extend(await (build_probe or default_build_probe)(working_dir))
            out.ran.add(BUILD_CATEGORY)
        except Exception as exc:
            out.failed[BUILD_CATEGORY] = f"the build probe failed: {exc}"
    for sc in SCANNERS:
        if sc.category not in categories or not sc.detect(working_dir):
            continue
        try:
            stdout = await run_command(sc.command, working_dir)
        except Exception as exc:
            out.failed.setdefault(sc.category, f"`{sc.command[0]}` could not run: {exc}")
            continue
        if isinstance(stdout, TimedOut):
            # A scanner that was killed for running too long did not answer, so this category is
            # UNVERIFIED — the same standing as a missing binary, and the opposite of a clean
            # result. Checked on the sentinel type rather than on emptiness: a scanner that
            # completed and printed nothing is genuinely clean, and failing that would park every
            # clean category as unverified forever. Only the sentinel carries "the process was
            # killed", which is the fact the split actually needs.
            out.failed.setdefault(sc.category, f"`{sc.command[0]}` timed out, so nothing was checked")
            continue
        try:
            parsed = _read_scan(sc, stdout, working_dir)
        except ValueError as exc:
            out.failed.setdefault(sc.category, f"`{sc.command[0]}` {exc}")
            continue
        out.findings.extend(parsed)
        out.ran.add(sc.category)
        out.failed.pop(sc.category, None)     # one working scanner is enough for this category
    return out


async def run_scanners(working_dir: str, categories: set[str],
                       run_command: Callable[[list[str], str], Awaitable[str]],
                       *, build_probe: Callable[[str], Awaitable[list[Finding]]] | None = None
                       ) -> list[Finding]:
    findings: list[Finding] = []
    if BUILD_CATEGORY in categories:
        # Not a Scanner: the pass/fail decision needs the process EXIT CODE, which the injected
        # run_command (stdout only) cannot give. Injected for the same reason the others are — so the
        # tests never shell out to a real toolchain.
        try:
            findings.extend(await (build_probe or default_build_probe)(working_dir))
        except Exception:
            pass                            # no build tooling / it blew up → no finding, never fatal
    for sc in SCANNERS:
        if sc.category not in categories or not sc.detect(working_dir):
            continue
        try:
            stdout = await run_command(sc.command, working_dir)
        except Exception:
            continue                        # tool not installed / failed → skip, never fatal
        try:
            parsed = _read_scan(sc, stdout, working_dir)
        except ValueError:
            continue                        # the scanner did not answer → skip, never fatal
        findings.extend(parsed)
    return findings
