"""Proving a fix in Glyph's own copy (docs/superpowers/specs/2026-11-28-issue-desk-fix-deploy-hunt-design.md §3–4).

The Worker only edits files; code does the rest here: commit the copy's diff, measure it, and run the
repository's OWN check twice in a scratch worktree of the copy —

  1. the branch with only the fix's test files added   → must FAIL (the test shows the bug);
  2. the whole fix                                      → must PASS (the fix removes it);

— both with the branch's own copy of every file that defines what a check runs (desk_policy:
check-definition), so a fix that rewrites `"test"` to `true` cannot prove itself.

Ignored dependency folders (node_modules, vendor) are linked from the copy into the scratch tree:
without them every check fails on "command not found", and a failure for that reason would read as
"the test shows the bug"."""
from __future__ import annotations

import asyncio
import os
import shlex
import shutil
import tempfile

from glyph.github.desk_policy import DiffStats, Proof, categories, is_test_file

CHECK_TIMEOUT_S = int(os.environ.get("GLYPH_CHECK_TIMEOUT_S", "180"))
_DEPENDENCY_DIRS = ("node_modules", "vendor", ".venv", "backend/.venv", "frontend/node_modules")


#: Every git call in a Worker's copy runs with hooks and fsmonitor off: the copy holds what a model
#: wrote, and a hook (or `core.fsmonitor = <cmd>`) would run it from Glyph's own git, unasked.
SAFE_GIT = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false")


async def _git(cwd: str, *args: str, author: str = "") -> tuple[int, str, str]:
    pre = list(SAFE_GIT)
    if author:
        name, _, rest = author.partition("<")
        pre += ["-c", f"user.name={name.strip() or 'Glyph'}", "-c", f"user.email={rest.rstrip('>').strip()}"]
    proc = await asyncio.create_subprocess_exec(
        "git", *pre, "-C", cwd, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL)
    out, err = await proc.communicate()
    return proc.returncode, out.decode(errors="replace"), err.decode(errors="replace")


async def changed_now(path: str) -> list[str]:
    """Every path git sees changed in the copy's working tree — modified, added, deleted, untracked."""
    _rc, out, _e = await _git(path, "status", "--porcelain", "-z", "--untracked-files=all")
    names, items = [], out.split("\0")
    i = 0
    while i < len(items):
        item = items[i]
        if len(item) > 3:
            names.append(item[3:])
            if item[0] in "RC":                     # a rename or copy carries its old name next
                i += 1
        i += 1
    return names


async def commit_fix(path: str, message: str, *, author: str, files: list[str] | None = None) -> str | None:
    """Commit the Worker's change in the copy as one commit; its sha, or None if nothing.

    `files`: exactly the files the Worker says the fix consists of (30/11: a fix of a few lines went out
    as 13,224, because `npm run` rebuilt two compiled CSS bundles the repository tracks). Only those that
    really changed are committed, and everything else a command wrote is put back, so the tree the
    Tester runs is the commit. None (an older report) commits everything, as before."""
    if files is None:
        await _git(path, "add", "-A")
    else:
        wanted = {f.strip().removeprefix("./") for f in files if f.strip()}
        chosen = [f for f in await changed_now(path) if f in wanted or any(f.startswith(w.rstrip("/") + "/")
                                                                          for w in wanted)]
        if chosen:
            await _git(path, "add", "-A", "--", *chosen)
    rc, _o, _e = await _git(path, "diff", "--cached", "--quiet")
    if rc == 0:
        return None
    rc, _o, err = await _git(path, "commit", "-q", "-m", message, author=author)
    if rc != 0:
        raise RuntimeError(f"could not commit the fix: {err.strip()}")
    if files is not None:                           # what the fix is not stays out of the tested tree
        await _git(path, "checkout", "--", ".")
        await _git(path, "clean", "-fd")
    rc, sha, _e = await _git(path, "rev-parse", "HEAD")
    return sha.strip()


async def changed_files(path: str, base: str, head: str) -> list[str]:
    _rc, out, _e = await _git(path, "diff", "--name-only", base, head)
    return [ln for ln in out.splitlines() if ln.strip()]


async def diff_stats(path: str, base: str, head: str) -> DiffStats:
    _rc, out, _e = await _git(path, "diff", "--numstat", base, head)
    files, lines = [], 0
    for ln in out.splitlines():
        parts = ln.split("\t")
        if len(parts) < 3:
            continue
        add, rem, name = parts[0], parts[1], parts[2]
        files.append(name)
        lines += 1 if add == "-" else int(add) + int(rem)       # a binary file counts as one line
    return DiffStats(files=files, lines=lines)


async def _scratch(path: str, sha: str) -> str:
    where = tempfile.mkdtemp(prefix=os.path.basename(path.rstrip("/")) + "-proof-",
                             dir=os.path.dirname(path.rstrip("/")))
    os.rmdir(where)
    rc, _o, err = await _git(path, "worktree", "add", "--detach", "--force", where, sha)
    if rc != 0:
        raise RuntimeError(f"could not make a scratch tree: {err.strip()}")
    for dep in _DEPENDENCY_DIRS:
        src = os.path.join(path, dep)
        dst = os.path.join(where, dep)
        if os.path.isdir(src) and not os.path.exists(dst):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.symlink(src, dst)
    return where


async def _drop_scratch(path: str, where: str) -> None:
    for dep in _DEPENDENCY_DIRS:
        link = os.path.join(where, dep)
        if os.path.islink(link):
            os.unlink(link)
    await _git(path, "worktree", "remove", "--force", where)      # by path — never `worktree prune`
    if os.path.isdir(where):
        shutil.rmtree(where, ignore_errors=True)


async def _take(where: str, overlay: dict[str, str]) -> None:
    """Put each file of `overlay` into the scratch tree as it is at its commit — or remove it when it
    does not exist there (a check definition the fix ADDED is not the branch's)."""
    for file, from_sha in overlay.items():
        rc, _o, _e = await _git(where, "checkout", from_sha, "--", file)
        if rc != 0:
            target = os.path.join(where, file)
            if os.path.isfile(target):
                os.remove(target)


_BUILD_CHECK_NAMES = {"npm build", "npm production", "npm compile", "npm prod"}
_DOCKER_EXEC_CMD = ("docker compose exec", "docker-compose exec", "docker exec")


def _all_checks(root: str, *, include_build: bool = False) -> list[dict]:
    """The repository's checks; when `include_build`, also include its detected compile/build script
    (safe inside a disposable scratch worktree, catching broken frontend bundles before merge/deploy)."""
    from glyph.tools.repo_check import RepoCheckTool
    checks = list(RepoCheckTool(root=root).available())
    if not include_build:
        return checks
    from glyph.agent.accept_runner import detect_project_checks
    seen = {c["name"] for c in checks}
    for c in detect_project_checks(root):
        name = c.get("name") or ""
        base = name.split(" (", 1)[0]
        cmd = (c.get("cmd") or "").lower()
        if name not in seen and base in _BUILD_CHECK_NAMES and not any(d in cmd for d in _DOCKER_EXEC_CMD):
            checks.append(c)
            seen.add(name)
    return checks


def _resolve_check_cmd(where: str, check_name: str, cmd: str, test_files: list[str] | None = None) -> str:
    """Use the repo's local venv pytest when present, and narrow pytest proofs to the fix's test files."""
    resolved = cmd
    if check_name == "pytest" or cmd.split()[:1] == ["pytest"]:
        for rel in (".venv/bin/pytest", "backend/.venv/bin/pytest"):
            candidate = os.path.join(where, rel)
            if os.path.isfile(candidate):
                rest = cmd[len("pytest"):] if cmd.startswith("pytest") else ""
                resolved = shlex.quote(candidate) + rest
                break
        py_tests = [f for f in (test_files or []) if f.endswith(".py") and os.path.isfile(os.path.join(where, f))]
        if py_tests:
            resolved = f"{resolved} {shlex.join(py_tests)}"
    return resolved


async def run_check(path: str, sha: str, check_name: str, *, overlay: dict[str, str] | None = None,
                    run=None, include_build: bool = False, test_files: list[str] | None = None) -> tuple[bool, str, bool]:
    """Run the repository's own check `check_name` on `sha` (plus `overlay`); (passed, output tail, ran).

    `ran` is False when the check does not exist or timed out: that is not a failure — a "before" run
    that never finished proves no bug."""
    if run is None:
        from glyph.tools.captured import run_shell_captured as run
    where = await _scratch(path, sha)
    try:
        await _take(where, overlay or {})
        chosen = next((c for c in _all_checks(where, include_build=include_build) if c["name"] == check_name), None)
        if chosen is None:
            return False, "no such check", False
        cmd = _resolve_check_cmd(where, check_name, chosen["cmd"], test_files=test_files)
        try:
            async with asyncio.timeout(CHECK_TIMEOUT_S):
                code, output = await run(cmd, cwd=where)
        except TimeoutError:
            return False, f"timed out after {CHECK_TIMEOUT_S}s", False
        return code == 0, (output or "")[-4000:], True
    finally:
        await _drop_scratch(path, where)


def _known_check(path: str, check_name: str) -> bool:
    from glyph.tools.repo_check import RepoCheckTool
    return any(c["name"] == check_name for c in RepoCheckTool(root=path).available())


async def prove(path: str, base: str, head: str, check_name: str, *, run=None) -> Proof:
    """Fails with only the fix's tests on `base`, passes with the whole fix — check definitions from `base`."""
    if not check_name or not _known_check(path, check_name):
        return Proof(ran=False, check=check_name, failed_before=False, passed_after=False,
                     detail="no check of the repository's own was named" if not check_name
                     else f"the repository has no check named {check_name!r}")
    changed = await changed_files(path, base, head)
    tests = {f: head for f in changed if is_test_file(f)}
    test_files = sorted(tests)
    definitions = {f: base for f in changed if "check-definition" in categories([f])}
    before_ok, before, before_ran = await run_check(path, base, check_name, overlay=tests, run=run,
                                                    test_files=test_files)
    if not before_ran:
        return Proof(ran=False, check=check_name, failed_before=False, passed_after=False,
                     detail=f"before: {before[-600:]}")
    after_ok, after, after_ran = await run_check(path, head, check_name, overlay=definitions, run=run,
                                                 test_files=test_files)
    return Proof(ran=before_ran and after_ran, check=check_name, failed_before=not before_ok, passed_after=after_ok,
                 detail=f"before: {before[-600:]}\nafter: {after[-600:]}")


async def checks_still_pass_detail(path: str, base: str, head: str, *, run=None) -> tuple[bool, str]:
    """Every repository check (including compile/build checks in the scratch worktree) that passes on
    `base` still passes on `head` (definitions from `base`). Returns (ok, failure_detail)."""
    changed = await changed_files(path, base, head)
    definitions = {f: base for f in changed if "check-definition" in categories([f])}
    for check in _all_checks(path, include_build=True):
        ok_before, _o, _ran = await run_check(path, base, check["name"], run=run, include_build=True)
        if not ok_before:
            continue
        ok_after, out_after, ran_after = await run_check(path, head, check["name"], overlay=definitions,
                                                         run=run, include_build=True)
        if not ok_after or not ran_after:          # a check that did not finish cannot vouch for the fix
            tail = (out_after or "").strip()[-1200:]
            detail = f"`{check['name']}` passed on the branch and fails with the fix."
            if tail:
                detail += f"\n\n{tail}"
            return False, detail
    return True, ""


async def checks_still_pass(path: str, base: str, head: str, *, run=None) -> bool:
    """Every repository check (including build checks) that passes on `base` still passes on `head`."""
    ok, _detail = await checks_still_pass_detail(path, base, head, run=run)
    return ok
