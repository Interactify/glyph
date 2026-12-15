"""Phase 1b: build the fix directive + the DETERMINISTIC gate that decides whether a fix is accepted.
The gate never trusts the subagent's self-report — it re-runs the project's test command, re-scans the
specific tool to confirm the finding is gone and no new findings appeared, and checks the diff is
scoped. The scanner `run_command(argv, cwd)->stdout` is injected so the re-scan/diff are testable; the
test-suite runner runs the project's own test command (checking the exit code) and is monkeypatched in
tests."""
from __future__ import annotations

import asyncio
import os
from typing import Awaitable, Callable

from glyph.procgroup import command_shell, group_pgid, reap_group
from glyph.improve.sources import BUILD_CATEGORY, run_scanners
from glyph.improve import ci_guard, contract_drift, schema_guard, test_honesty, vendor_guard
from glyph.agent import accept_runner

_DEP_MANIFESTS = {"package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock",
                  "bun.lock", "bun.lockb",
                  "requirements.txt", "pyproject.toml", "poetry.lock", "uv.lock",
                  "Pipfile", "Pipfile.lock",
                  "Cargo.toml", "Cargo.lock", "go.mod", "go.sum",
                  # the scope check is only as general as this list: an advisory fix in an
                  # ecosystem missing from it is rejected for touching its own lockfile.
                  "composer.json", "composer.lock", "Gemfile", "Gemfile.lock",
                  "mix.exs", "mix.lock", "pubspec.yaml", "pubspec.lock"}


#: Directory names that hold tests in stacks that don't mark them in the filename (Rust, Jest, PHPUnit).
_TEST_DIRS = {"__tests__", "__test__", "spec", "specs"}
#: `<sep>test.<ext>` / `<sep>spec.<ext>` suffixes, where the separator is REQUIRED — matching a bare
#: "test.java" would also match 'Latest.java', 'Contest.cs', 'protest.php', which are ordinary source.
_TEST_SEPS = ("_", "-", ".")
_TEST_STEMS = ("test", "tests", "spec", "specs")
_TEST_EXTS = (".py", ".go", ".rb", ".exs", ".dart", ".ts", ".tsx", ".js", ".jsx", ".java", ".kt",
              ".cs", ".php", ".swift", ".rs", ".scala", ".m")


def _scope_message(offenders: list[str], allowed: str) -> str:
    """Why the scope check failed, in the words the retry needs. `gate_feedback` builds the
    self-repair prompt out of `failures`, and scope never put anything there — a rejected fix was
    told only "gate failed: scoped_diff" and wrote the same out-of-scope file again."""
    return (f"these files are outside what this fix may touch: {', '.join(sorted(offenders))}. "
            f"{allowed} Remove them from the branch and commit again.")


def area_in_repo(proposal: dict) -> str:
    """The proposal's area as a path INSIDE its own repository.

    A proposal's `area` is addressed project-level — `<part>/<path>` — because the board
    and `_area_root` both need to know which repository it names. Everything that runs inside a
    checkout needs the other half: the agent is told to work in that folder, and the scoped-diff
    gate compares it against `git diff --name-only`, which is repo-relative. Handed the prefixed
    form, the agent was pointed at a path the checkout does not have and the gate could never match
    — so every ui/ux/design fix on a multi-repo project failed as "out of scope", was retried once
    against the same impossible area, and its lane was then skipped."""
    area = str(proposal.get("area") or "").strip()
    part = str(proposal.get("part") or "").strip()
    if part and (area == part or area.startswith(part + "/")):
        return area[len(part):].lstrip("/")
    return area


def _looks_test(path: str) -> bool:
    """Test file by FILENAME or an unambiguous test DIRECTORY. This is not just a heuristic for the scope
    check any more — it decides whether a fix is backed by a test at all, so it has to recognise the
    conventions of every stack Glyph works in, not only Python/JS, and must not sweep up source files
    whose name merely ENDS in 'test' ('Latest.java', 'Contest.cs', 'protest.php')."""
    segs = path.split("/")
    lower = [p.lower() for p in segs]
    raw = segs[-1]
    if any(p in _TEST_DIRS for p in lower[:-1]):
        return True
    if lower[:-1] and lower[0] in ("test", "tests"):        # Rust/Go/Elixir top-level test trees
        return True
    if lower[-1].startswith(("test_", "test-", "spec_", "spec-")):
        return True
    stem, _, dot = raw.rpartition(".")
    if not stem or ("." + dot.lower()) not in _TEST_EXTS:
        return False
    # Separator forms (a_test.go, a.test.ts, a-spec.js) …
    if any(stem.lower().endswith(sep + s) for sep in _TEST_SEPS for s in _TEST_STEMS):
        return True
    # … and CamelCase (AuthTest.java, UserTests.cs). The capital is what distinguishes these from
    # ordinary source that merely ends in the letters 'test' ('Latest.java', 'Contest.cs').
    return stem.endswith(("Test", "Tests", "Spec", "Specs"))


def detect_pkg_manager(working_dir: str) -> str:
    """The JS package manager in use, by lockfile: 'pnpm' | 'yarn' | 'npm' | '' (not a JS project)."""
    if _looks(working_dir, "pnpm-lock.yaml"):
        return "pnpm"
    if _looks(working_dir, "yarn.lock"):
        return "yarn"
    if _looks(working_dir, "package-lock.json") or _looks(working_dir, "package.json"):
        return "npm"
    return ""


def _looks(working_dir: str, name: str) -> bool:
    from pathlib import Path
    return (Path(working_dir) / name).exists()


# Each JS package manager pins a vulnerable TRANSITIVE dependency differently — using the wrong one is a
# silent no-op (npm `overrides` is ignored by pnpm/yarn), so the fix passes review but the vuln remains.
_PKG_OVERRIDE_HINT = {
    "pnpm": "This is a pnpm project: pin/upgrade the vulnerable transitive package via a `pnpm.overrides` "
            "entry in package.json (a top-level npm-style `overrides` is IGNORED by pnpm), then run "
            "`pnpm install` and commit the updated pnpm-lock.yaml.",
    "yarn": "This is a Yarn project: pin/upgrade the vulnerable transitive package via a `resolutions` "
            "entry in package.json, then run `yarn install` and commit the updated yarn.lock.",
    "npm": "This is an npm project: pin/upgrade the vulnerable transitive package via an `overrides` "
           "entry in package.json, then run `npm install` and commit the updated package-lock.json.",
}


#: Every fix lands in a system that is ALREADY RUNNING somewhere, with data in it and clients talking
#: to it — and a test suite cannot see that system, because its database is always fresh and its
#: siblings are always at the same commit. So the reasoning has to be asked for up front. The three
#: bullets are not generic caution: they are the three ways a change that passed every check still
#: broke, or silently failed to reach, a live deployment.
_LIVE_SYSTEM = (
    "\n\nThis code is already running somewhere, with real data in it. Before you write the fix, work "
    "out how the change reaches that running system, and state it in your final message.\n"
    "- Schema: NEVER edit a migration that is already committed. A database that has applied it will "
    "not run it again, so the edit reaches a fresh test database and nothing else. Write a NEW forward "
    "migration, and check it against data that already exists — rows that would violate a new "
    "constraint, a column that needs backfilling before it can be NOT NULL.\n"
    "- Renamed or moved fields: whatever reads the old name breaks the moment this deploys — another "
    "repository in this project, a queued job, a stored document, a client that has not shipped yet. "
    "Name what reads it, or make the change additive so both names work until they have caught up.\n"
    "- Defaults and configuration: changing a default changes behaviour in every environment that "
    "never set the value. If the new default needs infrastructure that may not be present, leave the "
    "old default alone and make the new one opt-in.\n"
    "If the change cannot be applied to a running system without a human deciding something, say so "
    "plainly and stop. That is a useful answer; a fix that quietly assumes an empty database is not."
)


#: Asked for a test, a fix will reach for the cheapest thing that satisfies the counterfactual — and
#: the cheapest thing is a test that opens the file just edited and asserts the new text is in it.
#: Seven of twenty test files in one repository on the board were exactly that. The gate now catches
#: them (`test_honesty`), but being told up front is cheaper than being rejected.
_REAL_TEST = (
    "\nThe test must exercise BEHAVIOUR. Do not write a test that reads a source or config file and "
    "asserts its text — that goes red before your change and green after while verifying nothing, and "
    "it is rejected. Resolve the thing through the framework, call the endpoint, run the command, and "
    "assert on what the code returns or does. If the change genuinely has no observable behaviour, say "
    "so instead of manufacturing a test for it."
)


def gate_feedback(gate: dict) -> str:
    """Turn a rejected gate result (or a persisted `last_gate` summary — same keys) into feedback the
    next attempt can act on (the blog's route-back). Used for self-repair AND a user-triggered Retry."""
    lines = [f"A previous attempt was REJECTED by the verification gate: {gate.get('reason', '')}."]
    for name, out in (gate.get("failures") or {}).items():
        lines.append(f"\n[{name}] output:\n{(out or '')[:1500]}")
    lines.append("\nDiagnose the underlying cause and make every gate check pass this time.")
    return "\n".join(lines)


def gate_summary(result: dict) -> dict:
    """A compact, persistable snapshot of WHY a gate rejected a fix — stored on the failed proposal so
    the UI can show the reason, which checks passed/failed, and the failing output (bounded)."""
    out = {"reason": result.get("reason", ""),
           "checks": dict(result.get("checks") or {}),
           "failures": {k: (v or "")[:2000] for k, v in (result.get("failures") or {}).items()},
           "diff_stat": result.get("diff_stat", "")}
    # Advisory signals: recorded even when they don't gate, so a human reviewing a subjective delivery
    # can see whether the change is actually backed by a test (and whether it stayed in scope).
    for key in ("scoped_diff", "regression_verdict", "regression_reason", "build_baseline_red",
                "judged_by", "layers_ran", "unverified", "contract_drift", "contract_drift_rows"):
        if key in result:
            out[key] = result[key]
    return out


def _known_facts(src: dict) -> str:
    """The advisory details the scan already captured, as lines the fix session can act on directly."""
    out = []
    for a in (src.get("affected") or []):
        out.append(f"- {a['installed']} is installed"
                   + (f" and must reach {a['needs']}" if a.get("needs") else "")
                   + (f", pulled in via {a['via']}" if a.get("via") else ""))
    if len(src.get("affected") or []) > 1:
        out.append("- Those are SEPARATE copies: each needs its own override, and fixing one still "
                   "leaves the package reported as vulnerable.")
    if src.get("vulnerable_versions"):
        out.append(f"- Affected range: {src['vulnerable_versions']}")
    for path in (src.get("dep_paths") or [])[:3]:
        if not (src.get("affected")):
            out.append(f"- Pulled in via: {path}")
    ids = list(src.get("cves") or []) + list(src.get("ghsas") or [])
    if ids:
        out.append("- Advisory: " + ", ".join(ids))
    for u in (src.get("advisory_urls") or [])[:2]:
        out.append(f"- Reference: {u}")
    return "\n".join(out)


def build_fix_directive(proposal: dict, *, pkg_manager: str = "") -> str:
    if proposal.get("category") == "issue":
        # A human asked for this specific thing, and there is no scanner finding to re-check. The only
        # local proof it's done is a test that fails on today's code and passes after the fix — so demand
        # it first, and say plainly that the gate verifies exactly that.
        base = (f"Resolve this GitHub issue on a NEW git branch: {proposal.get('title')}.\n"
                f"{proposal.get('rationale', '')}\n\n"
                f"Work test-first, inside `{area_in_repo(proposal)}`:\n"
                f"1. Write a test that encodes what the issue asks for and FAILS on the current code — "
                f"that failure is the proof you reproduced the problem.\n"
                f"2. Make the smallest change that turns it green.\n"
                f"3. Keep the FULL test suite green.\n"
                f"The gate re-runs your new test WITHOUT your fix: if it still passes, the fix is "
                f"rejected as unproven. Do not merge or push.")
        base += _REAL_TEST
    elif proposal.get("tier") == "subjective":
        base = (f"Make this {proposal.get('category')} improvement to {area_in_repo(proposal)} on a NEW git "
                f"branch: {proposal.get('title')}. {proposal.get('rationale', '')} — "
                f"{proposal.get('planned_change', '')}\n"
                f"Follow the Improve code skill: branch, scoped change WITHIN the area only, keep the FULL "
                f"test suite green, scoped diff. Where the change is testable, add a test that FAILS "
                f"without it — that's the only local proof it works. Do not merge or push.")
        base += _REAL_TEST
    else:
        src = proposal.get("source", {})
        where = f"{src.get('file')}:{src.get('line')}" if src.get("file") else "the dependencies"
        title = (proposal.get("title") or "").strip()
        rationale = (proposal.get("rationale") or "").strip()
        # The title is "[tool] rule: <message>" and the rationale IS that message, so saying both put
        # the same sentence twice at the top of every directive.
        tail = f" {rationale}" if rationale and rationale[:60] not in title else ""
        base = (f"Fix this {proposal.get('category')} finding on a NEW git branch, minimally, without "
                f"changing unrelated behaviour: {src.get('tool')} rule {src.get('rule_id')} at {where} — "
                f"{title}.{tail}\n")
        # What we ALREADY know. Without this the session starts from the advisory headline alone and
        # goes searching the web for a fixed version that has been sitting in the proposal all along —
        # the subjective branch above has always passed `planned_change` through; this one never did.
        if proposal.get("planned_change"):
            base += f"\nWhat to do: {proposal['planned_change'].strip()}\n"
        known = _known_facts(src)
        if known:
            base += "\nWhat the scan already established (don't go looking this up again):\n" + known + "\n"
        if proposal.get("category") == "dependencies":
            # A dependency advisory has no behaviour to observe — the defect is which version the
            # manifest resolves. The only test writable against that re-implements the scanner from a
            # hardcoded range, and its RED has to be staged by restoring the old manifest, so it proves
            # a file changed rather than that anything works. Asking for one produced a pile of
            # version-assert files nothing ever ran. The re-scan is the oracle; the build is what
            # catches the real risk of a pin — a version forced through a tree that never expected it.
            base += ("\nFollow the Harden skill exactly: branch, minimal change to the dependency "
                     "manifests ONLY (the gate rejects any other file), then run the project's build "
                     "and its full test suite. Do not merge or push.\n"
                     "Do NOT write a test for this fix. A test that asserts a version number or the "
                     "presence of an overrides entry only restates the change you just made. The "
                     "scanner's re-scan is the proof the finding is gone, and the build is the proof "
                     "the new version still works.\n"
                     "If the vulnerable package is a DIRECT dependency, upgrade it where it is "
                     "declared. Reach for an override/resolution only for a transitive package you "
                     "cannot reach any other way.")
            if pkg_manager in _PKG_OVERRIDE_HINT:
                base += "\n" + _PKG_OVERRIDE_HINT[pkg_manager]
        else:
            base += (f"\nFollow the Harden skill exactly: branch, RED regression test, minimal fix in "
                     f"{src.get('file') or 'the finding'} only, GREEN, keep the full suite green, "
                     f"scoped diff. Do not merge or push.")
    if proposal.get("category") != "dependencies":
        base += _LIVE_SYSTEM
    base += _explore_guidance(proposal.get("source") or {})
    feedback = (proposal.get("source") or {}).get("repair_feedback")
    if feedback:                                          # self-repair retry: tell the model what failed
        base += f"\n\nIMPORTANT — this is a self-repair retry. {feedback}"
    return base


def _explore_guidance(src: dict) -> str:
    """The sharpened target a prior read-only Explore run produced for this proposal — the concrete
    proof a fix should meet, and what it should expect to touch. A proposal from a scan or a review
    often doesn't say how you'd know it worked; this is where that answer, once investigated, reaches
    the fix session.

    Read from `source.explore` rather than folded into `planned_change` itself: an Explore run can be
    re-run, and `source.explore` is simply overwritten wholesale each time, so there's no accumulation
    to undo the way there would be if this were appended into `planned_change` directly.

    Silently absent when no explore ran, its answer couldn't be read, or it found the premise didn't
    hold: fixing something an investigation already found not to be real would compound the mistake,
    not correct it."""
    exp = src.get("explore") or {}
    if exp.get("status") != "reported" or not exp.get("premise_holds"):
        return ""
    lines = []
    if exp.get("touches"):
        lines.append("Expected to touch: " + ", ".join(exp["touches"]))
    if exp.get("success_criteria"):
        lines.append("How to prove it worked: " + exp["success_criteria"])
    if not lines:
        return ""
    return "\n\nFrom an earlier investigation of this proposal:\n" + "\n".join(f"- {l}" for l in lines)


def _is_test_check(c: dict) -> bool:
    return "test" in ((c.get("name", "") + " " + c.get("cmd", "")).lower())


def _project_checks(working_dir: str) -> list[dict]:
    try:
        return [c for c in accept_runner.detect_project_checks(working_dir) if c.get("type") == "command"]
    except Exception:
        return []


def _test_checks(working_dir: str) -> list[dict]:
    """The project's detected test command(s) — a command check whose name/cmd mentions 'test'."""
    return [c for c in _project_checks(working_dir) if _is_test_check(c)]


def _build_checks(working_dir: str) -> list[dict]:
    """The project's non-test machine checks — build/typecheck/lint (e.g. `npm run build`, `tsc`, lint).
    A fix that passes unit tests but breaks the build must still be rejected (the blog's Build layer)."""
    return [c for c in _project_checks(working_dir) if not _is_test_check(c)]


def project_has_tests(working_dir: str) -> bool:
    return bool(_test_checks(working_dir))


def has_verification(working_dir: str, preview_url: str | None = None) -> bool:
    """Can a fix be machine-verified here at all? A unit-test suite, OR build/typecheck/lint checks, OR a
    preview URL (boot smoke). evaluate_fix runs whichever exist — so a test-less web app that still has a
    `build`/`lint` script (or a preview URL) is gate-able and should NOT be refused as 'no tests'."""
    return bool(_test_checks(working_dir) or _build_checks(working_dir) or preview_url)


async def _run_command_checks(working_dir: str, checks: list[dict]) -> dict:
    """Run each command check; stop at the first failure. {'passed', 'output', 'ran'}. Own subprocess
    (not the injected scanner run_command) because the pass/fail decision needs the exit code.

    Empty → passed, and that stays: a project that genuinely has no tests must never be REJECTED for
    it (`has_verification` already refuses one with no verification of any kind). But `passed: True`
    with nothing behind it was byte-identical to a suite that executed and was green, so `ran` says
    which of the two happened. Without it, `evaluate_fix` recorded `common["suite"] = True` either
    way and nothing downstream could tell them apart — on a real managed board that meant 24 fixes
    merged into a repository with no detectable test command, each reporting a green suite layer.
    Exactly the split `sources.ScanRun.ran` and the `TimedOut` sentinel make one layer down.

    `ran` counts commands LAUNCHED, which is neither `len(checks)` nor "how many passed":
      * a check carrying no command is skipped and never counted — the list said the repository had a
        suite while nothing executed, and counting the list would report that as verification;
      * the loop stops at the first failure, so the checks after it were never reached;
      * a check that FAILED is counted. A red layer is the most verified a layer can be, and
        counting only green would collapse a failing suite into an absent one — the same defect,
        inverted.
    It does NOT say the checks were meaningful: a suite of one skipped test executes and counts 1.
    That is a question about the project's tests, and no runner can answer it from out here."""
    ran = 0
    for c in checks:
        cmd = (c.get("cmd") or c.get("command") or "").strip()
        if not cmd:
            continue
        ran += 1
        proc = None
        pgid = None
        try:
            # start_new_session so the reap below can kill the WHOLE process group: the command runs
            # under a shell, so the real test runner is a grandchild and proc.kill() would leave it
            # running — burning CPU and holding ports/fixtures against the next run. (One mechanism,
            # shared with tools/shell.py, tools/captured.py and plugins/godot/tool.py: glyph.procgroup.)
            proc = await asyncio.create_subprocess_shell(
                cmd, cwd=working_dir, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                start_new_session=True, executable=command_shell())
            pgid = group_pgid(proc)       # right after spawn; see procgroup.group_pgid for why
            async with asyncio.timeout(300):
                out, _ = await proc.communicate()
            if proc.returncode != 0:
                tail = (out or b"").decode("utf-8", "replace")[-2000:]
                return {"passed": False, "ran": ran, "output": f"[{c.get('name') or cmd}] {tail}"}
        except Exception as e:
            return {"passed": False, "ran": ran, "output": f"[{c.get('name') or cmd}] {e}"}
        finally:
            # EVERY exit path, not just the exception one. The reap used to live in `except`, which
            # meant a check that backgrounded a dev server and then exited 0 — the ordinary shape of
            # `npm run dev &` — never reached it: nothing raised, so nothing was cleaned up.
            if reap_group(pgid) and proc is not None and proc.returncode is None:
                await proc.wait()     # only when we actually killed it, and SIGKILL cannot be blocked
    return {"passed": True, "ran": ran, "output": "ok"}


async def _run_test_suite(working_dir: str) -> dict:
    """Run the project's test command(s). Monkeypatched in tests."""
    return await _run_command_checks(working_dir, _test_checks(working_dir))


async def _run_build_suite(working_dir: str) -> dict:
    """Run the project's build/typecheck/lint command(s)."""
    return await _run_command_checks(working_dir, _build_checks(working_dir))


async def failing_build_checks(working_dir: str) -> list[dict]:
    """[{'name', 'output'}] for the project's build/typecheck/lint checks that fail RIGHT NOW. The
    runner stops at the first failure, so this is at most one entry — fix it, re-scan, see the next."""
    res = await _run_build_suite(working_dir)
    if res.get("passed"):
        return []
    out = res.get("output") or ""
    name = "build"
    if out.startswith("[") and "]" in out:                 # the runner prefixes "[<check name>] "
        head, _, tail = out[1:].partition("]")
        name, out = head or name, tail.lstrip()
    return [{"name": name, "output": out}]


async def baseline_suite_state(working_dir: str) -> dict:
    """Is the project's test suite green on the tree as it stands RIGHT NOW?

    Called by dispatch before a fix session touches anything, so `evaluate_fix` can tell a suite the
    fix broke from one that was never green. A project with no test command is green (nothing to
    run) — which is why this cannot replace `has_verification`, only inform the gate."""
    res = await _run_test_suite(working_dir)
    return {"passed": bool(res.get("passed")), "output": (res.get("output") or "")[:2000]}


async def baseline_build_state(working_dir: str) -> dict:
    """Is the project's build/typecheck/lint green on the tree as it stands RIGHT NOW? Called by
    dispatch before a fix session touches anything, so `evaluate_fix` can tell a build the fix broke
    from one it merely inherited. A project with no build command is green (nothing to break)."""
    res = await _run_build_suite(working_dir)
    return {"passed": bool(res.get("passed")), "output": (res.get("output") or "")[:2000]}


async def _diff_changed(working_dir, base_ref, run_command) -> tuple[str, list[str]]:
    """(display stat, changed paths). The paths come from `--name-only`, NOT from parsing `--stat`:
    --stat is human display text that truncates long paths to `.../tail.tsx` and renders renames as
    `old => new`, which is fine to show but wrong to compute with."""
    try:
        diff_stat = await run_command(["git", "diff", "--stat", base_ref, "--"], working_dir)
    except Exception:
        diff_stat = ""
    try:
        names = await run_command(["git", "diff", "--name-only", base_ref, "--"], working_dir)
    except Exception:
        names = ""
    # Nothing is filtered. A leftover `docs/atlas/` was dropped here while Glyph generated it, so a
    # diff of only those files read as "changed nothing" — which after the atlas's deletion
    # contradicts `dev_env.changed_paths`, the component gate's own reading of the same tree.
    changed = [ln.strip() for ln in names.splitlines() if ln.strip()]
    return diff_stat, changed


async def _untracked(working_dir: str, run_command) -> list[str]:
    """Paths that exist but git doesn't track yet. `git diff` cannot see them, and a brand-new test file
    the fix session never `git add`-ed is exactly that — so without this the oracle would conclude 'no
    test' about a fix that DID bring one."""
    try:
        out = await run_command(["git", "status", "--porcelain", "--untracked-files=all"], working_dir)
    except Exception:
        return []
    return [ln[3:].strip() for ln in (out or "").splitlines() if ln.startswith("?? ")]


def _copy_into(src_root: str, dst_root: str, rel_paths: list[str]) -> list[str]:
    """Copy `rel_paths` from one tree into another, creating parents. Returns the ones that landed."""
    import shutil
    done = []
    for rel in rel_paths:
        src, dst = os.path.join(src_root, rel), os.path.join(dst_root, rel)
        try:
            if not os.path.isfile(src):
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            done.append(rel)
        except OSError:
            continue
    return done


async def _vacuous_tests(working_dir: str, tests: list[str], changed: list[str]) -> dict[str, list[str]]:
    """Of the tests the oracle credited, the ones that only restate the diff. Reads them off disk —
    the fix may not have committed them yet, which is exactly why the oracle looks at untracked files
    too."""
    non_test = [c for c in changed if not _looks_test(c)]
    if not tests or not non_test:
        return {}
    sources: dict[str, str] = {}
    for rel in tests:
        try:
            with open(os.path.join(working_dir, rel), encoding="utf-8", errors="replace") as fh:
                sources[rel] = fh.read()
        except OSError:
            continue
    return test_honesty.vacuous_tests(sources, non_test)


async def regression_check(working_dir: str, base_ref: str, changed: list[str],
                           run_command: Callable[[list[str], str], Awaitable[str]]) -> dict:
    """The LOCAL oracle for work that has no deterministic finding: is the fix actually backed by a test
    that proves it?

    A green suite only shows nothing broke — not that the thing you asked for now works. So we build the
    counterfactual: a throwaway git worktree at `base_ref` (the code WITHOUT the fix) with only the new
    test files copied in, and require the suite there to go RED, naming one of those tests. A test that
    still passes without the fix proves nothing.

    Two hard rules learned the hard way:
      * It NEVER touches the user's working tree. The fix can still be uncommitted at gate time, and
        reverting files in place risks destroying it — a worktree is created and removed instead.
      * When it cannot judge (no test command, the worktree wouldn't build/run, a timeout, a red it
        can't attribute to the new test) it returns verdict "unknown" and does NOT gate. A gate that
        guesses is worse than one that admits it doesn't know.

    Returns {'ok', 'verdict', 'reason', 'tests'} where verdict is
    proven | not_proving | no_test | unknown. Only `no_test` and `not_proving` are failures.
    """
    import shutil
    import tempfile

    # Untracked paths count: a brand-new test file the session never `git add`-ed is invisible to
    # `git diff`, and treating that as "no test" would reject exactly the test-first work we asked for.
    everything = list(dict.fromkeys(list(changed) + await _untracked(working_dir, run_command)))
    tests = [c for c in everything if _looks_test(c)]
    if not tests:
        return {"ok": False, "verdict": "no_test", "tests": [],
                "reason": "no test was added or updated — nothing proves this fix does what was asked"}
    if not _test_checks(working_dir):
        # Nothing to run the counterfactual WITH. _run_test_suite would trivially "pass" and we'd
        # wrongly conclude the test proves nothing.
        return {"ok": True, "verdict": "unknown", "tests": tests,
                "reason": "no test command detected in this project — could not verify the test"}

    tmp = tempfile.mkdtemp(prefix="glyph-oracle-")
    tree = os.path.join(tmp, "base")
    made = False
    try:
        try:
            await run_command(["git", "worktree", "add", "--detach", "--force", tree, base_ref], working_dir)
        except Exception:
            pass
        made = os.path.exists(os.path.join(tree, ".git"))
        if not made:
            return {"ok": True, "verdict": "unknown", "tests": tests,
                    "reason": "could not check out the pre-fix code to verify the test against"}
        if not _test_checks(tree):
            # The pre-fix tree has no runnable test command (the fix may have ADDED the test setup), so
            # `_run_test_suite` there would trivially "pass" and we'd blame the test.
            return {"ok": True, "verdict": "unknown", "tests": tests,
                    "reason": "the pre-fix code has no runnable test command — could not verify the test"}
        # BASELINE first, WITHOUT the new tests. This is what makes the verdict sound: the only
        # difference between the two runs is the new test, so the change in outcome IS the attribution.
        # (Matching test names in output was the earlier approach — it certified vacuous tests whose
        # mere import error mentioned the filename, and mis-blamed tests that never ran.)
        baseline = await _run_test_suite(tree)
        if not baseline["passed"]:
            return {"ok": True, "verdict": "unknown", "tests": tests,
                    "reason": "the pre-fix code doesn't pass its own tests here, so the new test can't "
                              "be judged against it"}
        if not _copy_into(working_dir, tree, tests):
            return {"ok": True, "verdict": "unknown", "tests": tests,
                    "reason": "could not stage the new test against the pre-fix code"}
        with_test = await _run_test_suite(tree)
        if with_test["passed"]:
            return {"ok": False, "verdict": "not_proving", "tests": tests,
                    "reason": ("the new test passes even WITHOUT the fix — it doesn't cover the reported "
                               "problem. Write a test that fails on the current code first.")}
        return {"ok": True, "verdict": "proven", "tests": tests,
                "reason": "the new test fails without the fix and passes with it"}
    finally:
        if made:            # scoped removal only — a repo-wide `worktree prune` could drop OTHER
            try:            # worktrees' records (Glyph's initiative captures, or the user's own)
                await run_command(["git", "worktree", "remove", "--force", tree], working_dir)
            except Exception:
                pass
        shutil.rmtree(tmp, ignore_errors=True)


async def evaluate_fix(working_dir: str, proposal: dict, *,
                       run_command: Callable[[list[str], str], Awaitable[str]], base_ref: str,
                       smoke: Callable[[], Awaitable[dict]] | None = None,
                       floor_only: bool = False) -> dict:
    # Verification layers both tiers must pass (the blog's Build + Unit + lifecycle): the full test
    # suite still green, the build/typecheck/lint still green, and — if a boot smoke is provided — the
    # app still serves. `outputs` carries each failing layer's tail so self-repair (Phase 2) can feed it
    # back. A layer with nothing to run (no build config / no smoke) passes; it is never a false fail.
    # Before ANY command runs. `_run_build_suite` executes the project's own build, which warms
    # caches inside node_modules — measuring after it would let the gate trip its own guard.
    _started = float((proposal.get("source") or {}).get("deps_started") or 0)
    suite = await _run_test_suite(working_dir)
    build = await _run_build_suite(working_dir)
    common = {"suite": bool(suite["passed"]), "build": bool(build["passed"])}
    outputs = {"suite": suite.get("output", ""), "build": build.get("output", "")}
    # How many checks each layer actually EXECUTED, straight from the runner. `common` above cannot
    # carry this: `passed: True` is what a layer reports both when its checks ran and were green and
    # when it had nothing to run at all, and the two were indistinguishable everywhere downstream.
    # The two COMMAND layers only. Smoke needs no count: it appears in `checks` exactly when a boot
    # smoke was passed in and awaited, so its presence there already means it ran.
    executed = {"suite": suite.get("ran"), "build": build.get("ran")}

    def _layer_ran(layer: str, detect) -> bool:
        """Did this layer put anything in front of the fix that could have come back red?

        Answered from what the runner COUNTED, not by asking detection a second time: a check the
        project declares with an empty command is skipped by `_run_command_checks`, so detection
        says "this repository has a suite" about a layer that launched nothing.

        A layer result carrying no count is an older or stubbed runner — never the real one, which
        always reports — and falls back to detection, the answer this gave before. Same rule as the
        two inherited-failure branches below: an absent measurement changes nothing. What it does
        NOT cover, in either direction: whether the checks that ran were WORTH running. A suite of
        skipped tests, a lint with every rule off, and a real suite all count the same here."""
        n = executed.get(layer)
        return bool(detect(working_dir)) if n is None else n > 0
    # A build that was ALREADY red at base_ref cannot judge this fix — the breakage is inherited, not
    # caused. Dispatch measures it on the untouched tree (source.baseline_build); when it says red and
    # the build is still red, drop the layer from the gating set rather than rejecting the fix for
    # someone else's compile error. Without this, every fix in such a repo is rejected on arrival and
    # burns its self-repair attempts chasing a failure it cannot fix within its scope. Absent
    # measurement (an older proposal) stays conservative: the build gates, as before.
    inherited_build_failure = (
        not common["build"]
        # ...except for a build proposal, where the red build IS the thing being fixed and must gate.
        and proposal.get("category") != BUILD_CATEGORY
        and ((proposal.get("source") or {}).get("baseline_build") or {}).get("passed") is False)
    if inherited_build_failure:
        common.pop("build")
        outputs.pop("build", None)
    # The same reasoning for the SUITE, and it is not a corner case. `npm init` writes
    #     "test": "echo \"Error: no test specified\" && exit 1"
    # and two of the four repositories on the real board still carry it. `has_verification` sees a
    # test script and lets the fix be dispatched; the suite then fails on a tree the fix never
    # touched, so every one of those 31 items is rejected on arrival, burns its self-repair
    # attempts chasing a failure outside its scope, and the lane is skipped after three. The
    # measurement is taken at dispatch on the untouched tree, exactly as the build's is. Absent (an
    # older proposal) stays conservative: the suite gates, as before.
    inherited_suite_failure = (
        not common["suite"]
        and ((proposal.get("source") or {}).get("baseline_suite") or {}).get("passed") is False)
    if inherited_suite_failure:
        common.pop("suite")
        outputs.pop("suite", None)
    if smoke is not None:
        sres = await smoke()
        common["smoke"] = bool(sres.get("passed"))
        outputs["smoke"] = sres.get("output", "")
    diff_stat, changed = await _diff_changed(working_dir, base_ref, run_command)
    # A rewritten migration is the one defect the layers above CANNOT see: the suite migrates a fresh
    # database, so the change looks applied, while every database that already ran that file — the
    # production one — never will. It is judged on the shape of the diff, for every tier, because it is
    # a hazard rather than a matter of quality.
    rewritten = await schema_guard.rewritten_since(working_dir, base_ref, run_command)
    # And whether it moved the judging somewhere this gate cannot see. A new GitHub Actions workflow
    # is invisible for the mirror-image reason: locally it never RUNS, so the suite is as green with
    # it as without. Verification here is local — the same rule that keeps `merge_pr` off `--auto`.
    added_ci = await ci_guard.added_since(working_dir, base_ref, run_command)
    if added_ci:
        outputs["verification_stays_local"] = ci_guard.guard_message(added_ci)
    # And what it did OUTSIDE version control. `.gitignore` hides a hand-patched dependency from
    # every check above; a fix that works only until the next install is not a fix.
    patched = vendor_guard.hand_edited(working_dir, _started, changed) if _started else []
    if patched:
        outputs["vendored_code_untouched"] = vendor_guard.guard_message(patched)
    # What the OTHER repositories still read. The suite cannot see them — they are at the commit they
    # started on and are not deployed by this merge — so a rename that is correct here breaks them
    # there. Advisory by design: renaming a field is legitimate work, and what needs deciding is the
    # rollout, which is a human's call.
    drift: list[dict] = []
    _sib_roots = (proposal.get("source") or {}).get("sibling_roots") or {}
    if _sib_roots:
        try:
            _diff_text = await run_command(["git", "diff", "-U0", base_ref, "--"], working_dir)
        except Exception:
            _diff_text = ""
        if _diff_text:
            drift = await contract_drift.find_drift(changed, _diff_text, _sib_roots,
                                                    run_command=run_command,
                                                    own_part=str(proposal.get("part") or ""))
    if rewritten:
        outputs["migrations_append_only"] = schema_guard.guard_message(rewritten)

    def _finish(checks: dict, ok_reason: str) -> dict:
        # A fix that changed nothing is not a delivery, whatever else passed. Every scope check below
        # reads `all(...) if changed else True`, so an EMPTY changeset satisfies all of them — nothing
        # was out of scope because nothing happened. A run that produced no commit came out
        # "accepted", and "Open PR" then failed with no commits between the branches. `changed` has
        # already had a leftover atlas filtered out, so regenerated docs can't stand in for work.
        checks = {"changed_something": bool(changed), **checks}
        if rewritten:
            checks["migrations_append_only"] = False
        if patched:
            checks["vendored_code_untouched"] = False
        if added_ci:
            checks["verification_stays_local"] = False
        # WHAT actually judged this fix. `changed_something` and `scoped_diff` describe the shape of
        # the diff, not whether it works: an empty-but-scoped change satisfies both. A repository
        # whose test script is `npm init`'s `exit 1` placeholder has its suite dropped as inherited
        # (see `inherited_suite_failure`), has no build, and cannot run the counterfactual — so a
        # subjective fix there passed on shape alone, and the board rendered a row of green ticks as
        # the evidence that verified it. Nothing had. Same rule as the scanner oracle: absence is not
        # proof, and a summary that cannot say what checked the work must say that instead.
        # A check counts only if it could have FAILED. `_run_test_suite`/`_run_build_suite` return
        # green when there is nothing to run — deliberately, so a project without them is never
        # falsely rejected — so their presence in `checks` says nothing on its own. Ask what the
        # runner OBSERVED (`ran`), not what detection would answer if asked a second time: a check
        # the project declares with no command in it is skipped by the runner, so detection says the
        # repository has a suite while nothing executed. This does NOT vouch for the checks that did
        # run — a suite whose every test is skipped executes and counts — only that something could
        # have come back red.
        judged = [k for k in ("suite", "build", "smoke", "finding_gone", "regression_test")
                  if k in checks
                  and (k != "suite" or _layer_ran("suite", _test_checks))
                  and (k != "build" or _layer_ran("build", _build_checks))]
        passed = all(checks.values())
        failed = [k for k, v in checks.items() if not v]
        reason = ok_reason if passed else "gate failed: " + ", ".join(failed)
        # only the failing layers that carry output (build/suite/smoke) are useful to feed back
        failures = {k: outputs[k] for k in failed if k in outputs and outputs[k]}
        res = {"passed": passed, "reason": reason, "checks": checks,
               "failures": failures, "diff_stat": diff_stat, "judged_by": judged,
               "layers_ran": {k: v for k, v in executed.items() if v is not None}}
        if passed and not judged:
            res["unverified"] = (
                "nothing could check this automatically — no runnable test suite, no build or "
                "lint command, no boot smoke for this repository, and no test proving the change. "
                "Read the diff before you merge it.")
            # And the one-line verdict, not only the advisory key beside it. Every `ok_reason` above
            # is written for the case where the layers RAN — "built and boots — ready for your
            # review" over a repository with neither a test nor a build command is a claim — and it
            # is the headline the board row and the PR body print, above the layer list. Qualify the
            # sentence rather than replace it, exactly as the inherited-build branch below does: the
            # verdict is still "accepted", and what it rests on is now part of the same line.
            res["reason"] += " (nothing could check this automatically)"
        if inherited_suite_failure:
            res["inherited_suite_failure"] = True
        if drift:
            res["contract_drift"] = contract_drift.drift_message(drift)
            res["contract_drift_rows"] = drift
        if inherited_build_failure:
            res["build_baseline_red"] = True
            res["reason"] += " (the build was already failing before this fix — not counted against it)"
        return res

    # Floor-only gate (goal-gap initiatives): a feature touches many files and has NO scope or
    # finding-gone oracle — the HUMAN accepts/rejects it. The gate is only a floor: it must still build,
    # keep the suite green, and boot. No scoped-diff check.
    if floor_only:
        return _finish(common, "built and boots — ready for your review")

    # Subjective tier: NO objective "finding gone" oracle — the human decides quality. The gate only
    # guarantees the change didn't break the suite/build/boot and stayed within the reviewed area.
    if proposal.get("tier") == "subjective":
        area = area_in_repo(proposal)
        if not area:
            scoped = False        # a whole-project subjective change has no scope guard → reject
        else:
            scoped = all(c == area or c.startswith(area + "/") or _looks_test(c) for c in changed) if changed else True
        # The LOCAL oracle. Subjective work has no machine-checkable "finding gone", so the only honest
        # proof is a test the fix itself brings: red without the fix, green with it. Verification stays
        # entirely local — never an external CI. Skipped when the run already failed (the counterfactual
        # costs a second suite run and can't tell us anything useful about an already-broken fix).
        if all(common.values()):
            regression = await regression_check(working_dir, base_ref, changed, run_command)
        else:
            regression = {"ok": True, "verdict": "unknown", "tests": [],
                          "reason": "skipped — the fix did not pass the basic checks"}
        # The counterfactual is sound about behaviour and blind to a test that reads the file the fix
        # just edited and asserts its new text: red before, green after, proving nothing. Only when
        # EVERY credited test is that shape is the verdict overturned — one honest test among them
        # still proves the fix.
        _credited = list(regression.get("tests") or [])
        _vacuous = await _vacuous_tests(working_dir, _credited, changed)
        if _credited and _vacuous and all(t in _vacuous for t in _credited):
            regression = {"ok": False, "verdict": "restates_the_diff", "tests": _credited,
                          "reason": test_honesty.vacuous_message(_vacuous)}
        if not regression["ok"]:
            outputs["regression_test"] = regression["reason"]
        # GATING for an adopted GitHub issue — a human asked for something specific, so "it works now"
        # must be demonstrable, not asserted. Advisory (recorded, not gating) for the rest: a spacing or
        # copy tweak legitimately has nothing to assert, and a human reviews every subjective delivery.
        if proposal.get("category") == "issue":
            res = _finish({**common, "scoped_diff": scoped, "regression_test": regression["ok"]},
                          "fixed, with a test behind it — ready for your review")
            res["regression_verdict"] = regression["verdict"]   # the honest verdict, alongside the check
            res["regression_reason"] = regression["reason"]
            return res
        # 'improvement' is inherently cross-cutting: a refactor / config centralisation legitimately
        # touches a shared config or sibling files beyond the reviewed area. Since the HUMAN reviews every
        # subjective delivery, scope is ADVISORY for improvement (recorded, not gating) — otherwise good
        # refactors get auto-rejected for touching one file outside `area`. ui/ux/design stay localised.
        if proposal.get("category") in ("improvement", "health"):
            # 'health' audit findings carry a ROUTE as their area (e.g. "/contact"), and the fix is in the
            # code, so a folder-scope check makes no sense — advisory, like a cross-cutting improvement.
            res = _finish(common, "accepted — ready for your review (quality is your call)")
            res["scoped_diff"] = scoped        # surfaced for the reviewer, does not gate
            res["regression_verdict"] = regression["verdict"]
            res["regression_reason"] = regression["reason"]
            return res
        res = _finish({**common, "scoped_diff": scoped},
                      "accepted — ready for your review (quality is your call)")
        res["regression_verdict"] = regression["verdict"]
        res["regression_reason"] = regression["reason"]
        return res

    # Verifiable tier: objective gate.
    src = proposal.get("source", {})
    category = proposal.get("category", "")
    rule_id, target_file = src.get("rule_id"), src.get("file")

    # A build failure is judged as a whole, not per file: the compiler reports whichever file it choked
    # on first, and that moves as errors are fixed, so a per-file oracle would call the fix done the
    # moment the error hops one file over. `common["build"]` above already IS the oracle — re-scanning
    # the category here would pay for a second full build to learn the same thing. Scope is advisory,
    # as for other cross-cutting work: a compile error is fixed in the broken file, its imports, and
    # sometimes a tsconfig or a missing @types package.
    if category == BUILD_CATEGORY:
        res = _finish(common, "the project builds again")
        res["scoped_diff"] = all(c == target_file or _looks_test(c) for c in changed) if changed else True
        return res

    # re-scan this category → finding gone + no NEW finding on the same file
    from glyph.improve.sources import scan as _scan
    run = await _scan(working_dir, {category}, run_command)
    findings = run.findings
    # "The finding is gone" is only proof if something LOOKED. Every scanner failure — the tool
    # missing from PATH, an unreachable registry, a timeout — is swallowed into an empty list that
    # reads exactly like a clean project, so an untouched vulnerability was certified, delivered and
    # reported verified. The asymmetry is what makes it dangerous: the same failure at scan time
    # merely produces no proposals. A scan that did not happen is not a pass; it is a refusal to
    # judge, and it says which tool to install.
    if category not in run.ran:
        why = run.failed.get(category) or (
            f"no {category} scanner recognised this project at gate time")
        res = _finish({**common, "verified": False}, "accepted")
        res["reason"] = f"could not verify the fix: {why}"
        res["unverifiable"] = why
        return res
    finding_gone = not any(f.rule_id == rule_id and f.file == target_file for f in findings)
    if target_file:
        no_new = not any(f.file == target_file and f.rule_id != rule_id for f in findings)
    else:
        # A finding with no file — every dependency advisory — cannot use "no new finding in the same
        # file" as its oracle: they ALL share the empty path, so the check matched every other
        # pre-existing vulnerability in the project and was unpassable in any repo with more than one.
        # (Observed: a correct tar-fs fix rejected because 15 unrelated advisories still existed.)
        # Compare identities against what was already there at dispatch instead, so a vulnerability the
        # fix genuinely INTRODUCED — bumping a package can do that — is still caught. Without a
        # baseline the two are indistinguishable, so the check is dropped rather than guessed at.
        baseline = src.get("baseline_findings")
        no_new = (None if baseline is None
                  else not any(f.rule_id != rule_id and f.rule_id not in set(baseline)
                               for f in findings))

    # diff scoped to the finding's file (+ its test); for a dependency finding, only manifests.
    if target_file:
        offenders = [c for c in changed if c != target_file and not _looks_test(c)]
        scoped = not offenders
        if offenders:
            outputs["scoped_diff"] = _scope_message(
                offenders, f"This fix may touch {target_file} and its test only.")
    else:
        # Manifests only. Test files were admitted here for a while because the Harden directive
        # demanded a RED regression test and obeying it otherwise guaranteed rejection — but the
        # directive was the half that was wrong: an advisory has no behaviour to test, so the only
        # test writable against it asserts a version number, which is a staler, narrower copy of the
        # re-scan already gating this fix. The directive no longer asks for one, and this refuses it.
        offenders = [c for c in changed if c.rsplit("/", 1)[-1] not in _DEP_MANIFESTS]
        scoped = not offenders
        if offenders:
            outputs["scoped_diff"] = _scope_message(
                offenders, "A dependency fix changes the dependency manifests and nothing else — "
                           "no test asserting the new version: the re-scan already proves that.")

    checks = {**common, "finding_gone": finding_gone, "scoped_diff": scoped}
    if no_new is not None:                   # None = unmeasurable (no baseline) → recorded, not gated
        checks["no_new_findings"] = no_new
    return _finish(checks, "accepted")
