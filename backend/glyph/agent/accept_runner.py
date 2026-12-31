"""Deterministic per-task acceptance checks — code runs the checks so 'done' doesn't rely on the
LLM's word. Pure + injected (run_command, http_get) so it is unit-tested. See
docs/superpowers/specs/2026-06-23-accept-runner-design.md."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shlex
from pathlib import Path

# Matches a relative file path: must contain a '/' or have a known file extension, no URL scheme.
# Examples: src/main.py, index.html, dist/bundle.js
# Non-examples: README (no extension, no slash), http://..., "build", "e.g.", "user.name"
# For the bare-filename branch: stem must start with lowercase/digit/underscore (kills "Node.js"-style
# tech-name false positives). Extension is restricted to a known allowlist (kills "user.name", "e.g.").
# Longer extensions that share a prefix with shorter ones MUST come first so the regex
# alternation (left-to-right, first-match wins) picks the full extension, not the prefix.
# Prefix collision groups resolved here:
#   ts/tsx  → tsx before ts
#   js/jsx/json → jsx and json before js
#   c/cpp/cfg   → cpp and cfg before c
#   h/html      → html before h  (already satisfied; kept explicit for clarity)
_KNOWN_EXT = r'tsx|jsx|json|html|scss|yaml|yml|cpp|cfg|svelte|py|ts|js|css|md|txt|sh|go|rs|java|rb|php|h|toml|ini|sql|vue|c'
_PATH_RE = re.compile(
    r'(?<![:/\\])'           # not preceded by :// or backslash (skip URLs)
    r'\b'
    r'('
    # path/with/slashes — the LAST segment must carry a known extension. Without that, ordinary
    # English containing a slash ("filled/empty cells", "shows/hides screens", "update/render")
    # parsed as a promised file, and the deliverable census then blocked finished work for a file
    # that was never a file. Losing extension-less targets (bin/run) is the cheaper mistake: a
    # check we skip is invisible, a check we invent stops a completed plan.
    r'[a-z0-9_.][a-zA-Z0-9_.-]*(?:/[a-zA-Z0-9_.-]+)*'
    r'/[a-zA-Z0-9_.-]*\.(?i:(?:' + _KNOWN_EXT + r'))(?![a-zA-Z0-9])'
    r'|[a-z0-9_][a-zA-Z0-9_-]*\.(?i:(?:' + _KNOWN_EXT + r'))(?![a-zA-Z0-9])'  # bare: known ext + no trailing ext-char
    r')',
)
_URL_RE = re.compile(r'https?://')
_FILE_NAME_RE = re.compile(r'[a-zA-Z0-9_.-]*\.(?i:(?:' + _KNOWN_EXT + r'))')


def extract_path_check(acceptance: str) -> dict | None:
    """Best-effort: if acceptance text clearly references a file path, return a file_exists check.
    Returns None when no path is identifiable (don't over-extract from prose)."""
    if not acceptance:
        return None
    if _URL_RE.search(acceptance):
        # Contains a URL — skip to avoid false positives from URL components
        return None
    for m in _PATH_RE.finditer(acceptance):
        path = m.group(1)
        if _path_shaped(path) or _backticked(acceptance, m.start(1), m.end(1)):
            return {"type": "file_exists", "path": path, "name": f"file_exists:{path}"}
    return None


def _path_shaped(path: str) -> bool:
    """No folder on the way is named like a file. "regions.js/alliances.js render modules present"
    names two files, and read as one path it was a file that exists nowhere: the census blocked a
    finished milestone (session b2ee5bda) whose regions.js and alliances.js were both on disk."""
    return not any(_FILE_NAME_RE.fullmatch(seg) for seg in path.split("/")[:-1])


def _backticked(text: str, start: int, end: int) -> bool:
    """The whole of a `code span`: written as a literal, so taken as one even when a folder in it
    is named like a file (`vendor/chart.js/index.js`)."""
    return text[start - 1:start] == "`" and text[end:end + 1] == "`"


# A command that only OBSERVES is safe to run unattended. This path is the only one that reads a
# command out of prose an LLM wrote, so anything that could write, publish, install or fetch is
# refused — the task then blocks exactly as it did before. Never a false pass; only a refusal to act.
_UNSAFE_IN_CHECK = (
    "rm ", "rmdir", "mv ", "cp ", "dd ", "mkfs", "chmod", "chown", "kill", "sudo", "su ",
    "git push", "git commit", "git reset", "git checkout", "git clean", "npm publish", "pip install",
    "npm install", "apt", "brew ", "curl", "wget", "ssh ", "scp ", "docker", "systemctl", "shutdown",
    "reboot", "truncate", "tee ", "touch ",
)
_CMD_RE = re.compile(r'\brun\s+`([^`]{2,400})`', re.I)
# Text-searching tools. A check built only out of these asks whether a string is present in a file
# the task is free to write — so the task can pass it by typing the string, and it is therefore not
# evidence of anything.
_TEXT_SEARCH = ("grep", "rg ", "ripgrep", "ack ", "egrep", "fgrep", "awk ", "sed -n", "findstr")


def _only_looks_for_text(cmd: str) -> bool:
    """Is this command nothing but a search for text in a file?

    Measured, and the reason this exists: a task's acceptance was
    ``grep -E 'collision_mask *= 2' camera/camera_rig.tscn``. A commit had just corrected that value
    2 -> 128 with the right reason (the PLAYER is on collision layer 2, so a detector masked at 2
    finds the player instead of occluders). The next task changed it back, to pass the gate. The
    gate did not miss the bug — it required it.

    A conjunction is judged as a whole: `test -f x && grep -q LITERAL x` is a grep wearing a file
    check as a hat, and running half of it would certify the half that proves nothing. Refusing
    leaves the task unverified, which is honest; passing it is not.
    """
    parts = [p.strip() for p in re.split(r'&&|\|\||;', cmd) if p.strip()]
    if not parts:
        return False
    return any(any(t in p.lower() for t in _TEXT_SEARCH) for p in parts)


def extract_command_check(acceptance: str) -> dict | None:
    """Read a runnable command out of an acceptance sentence, or None.

    The planner writes acceptance as ``Run `<command>` from the project root; exit code is 0.`` —
    a fact with an exit code. `run_checks` has taken a ``command`` check all along, but nothing ever
    produced one from this sentence, so tasks whose acceptance was literally a command were judged
    by a model instead. Measured on a real run: a task blocked with `check_results: []` while its
    acceptance passed when run by hand.
    """
    if not acceptance:
        return None
    m = _CMD_RE.search(acceptance)
    if not m:
        return None
    cmd = m.group(1).strip()
    if not cmd:
        return None
    low = cmd.lower()
    if any(bad in low for bad in _UNSAFE_IN_CHECK) or ">" in cmd or "|" in cmd:
        return None
    if _only_looks_for_text(cmd):
        return None
    return {"type": "command", "command": cmd, "name": f"acceptance: {cmd[:60]}"}


# ── a check read out of prose, judged where the work is ─────────────────────────────────────────
#
# A check Glyph SYNTHESIZED from an acceptance sentence names a path relative to nowhere in
# particular: the sentence was written about the work, not about the session's folder. Measured on
# a project of four sibling repositories: "node monitor-queue.js starts without a ReferenceError"
# became `file_exists:monitor-queue.js`, ran in the session's repository, where that file never
# lived, and blocked the task four times — while the fix sat committed in the sibling that holds
# monitor-queue.js. Checks the planner WROTE are not touched by any of this: they keep the session
# folder, where they were written from.

UNJUDGED_CHECKS_HEADER = "A check Glyph read out of the acceptance could not be judged"
#: A command that sets its own directory says where it runs, and is run as written: a `cd`/`pushd`
#: anywhere a command can start (after `&&`, `;`, a newline, a subshell, or inside `bash -c '…'`),
#: or a tool's own directory flag (`git -C`, `make -C`, `npm --prefix`, `yarn --cwd`, `pnpm --dir`).
_CD_RE = re.compile(r"""(?:^|&&|\|\||;|\(|\n|['"])\s*(?:cd|pushd)\s""")
_DIR_FLAG_RE = re.compile(r"""(?:^|\s)(?:-C|--prefix|--cwd|--dir|--directory)(?:\s|=)""")


def sets_its_own_directory(cmd: str) -> bool:
    return bool(_CD_RE.search(cmd or "") or _DIR_FLAG_RE.search(cmd or ""))


def not_independent(result: dict) -> bool:
    """Is this result barred from vouching for the task on its own? Either the task wrote the check
    itself (`self_authored`), or it is no evidence of the task's work at all (`not_the_work`: it ran
    in a repository the task never changed). Two reasons, kept in two fields so neither is shown as
    the other; every judgement of independence reads both."""
    r = result or {}
    return bool(r.get("self_authored") or r.get("not_the_work"))


def referenced_paths(cmd: str) -> list[str]:
    """The relative file paths a command names, in order — read the same way `extract_path_check`
    reads a path out of prose. `npm run cleanup` names none."""
    out: list[str] = []
    for m in _PATH_RE.finditer(cmd or ""):
        p = m.group(1)
        if p and p not in out:
            out.append(p)
    return out


def _real(path: str) -> str:
    return os.path.realpath(os.path.abspath(os.path.expanduser(str(path))))


def path_holds(outer: str, inner: str) -> bool:
    """`inner` is `outer` or below it — by path boundary, never by prefix."""
    o, i = _real(outer), _real(inner)
    return i == o or i.startswith(o.rstrip(os.sep) + os.sep)


def other_places(session_dir: str, places) -> list[tuple[str, str]]:
    """`places` ((label, root), in order) without duplicates and without any root that IS the
    session folder or holds it: a relative path there means the session folder, which is asked
    first anyway. That is what makes a single repository collapse to exactly today's behaviour —
    its own top is never a second place to look, even when the session sits in a subfolder."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for label, root in places or []:
        if not root:
            continue
        real = _real(root)
        if real in seen or (session_dir and path_holds(root, session_dir)):
            continue
        seen.add(real)
        out.append((label or os.path.basename(real.rstrip(os.sep)) or real, root))
    return out


def _exists_in(root: str, path: str) -> bool:
    try:
        return bool(path) and (Path(root) / path).exists()
    except (OSError, ValueError):
        return False


async def run_synthesized_checks(checks, session_dir, *, elsewhere, run_command, http_get):
    """`run_checks` for checks Glyph read out of prose, each resolved to where the work is.

    `elsewhere()` (async, asked only when the session folder does not hold the path) returns
    `(changed, parts)` or `(changed, parts, worked)`: the repositories the task changed since its
    baseline, the session's own first, and every registered part of the project — each a list of
    `(label, root)` — and, when known, the absolute paths the task changed (None: unknown).

    - A `file_exists` passes in the session folder as before; otherwise in the first repository the
      task changed that holds it, else the first part that does, and the result names where. Only a
      path that exists nowhere fails, as it always did.
    - A `command` runs where the file it names is: the session folder if it is there, else the same
      order. A command that names no file runs in the session folder when the task changed the
      session's repository or nothing at all (today's behaviour), else in the one other repository
      it changed. When nothing says where it belongs it is not run: it is reported as could not be
      judged (`passed` None) — never as a failure of the work.
    - With nowhere else to look (one repository), every check runs exactly as `run_checks` runs it.
    - A hit in a place where the task changed nothing is marked `not_the_work`: it may run and pass,
      but it is no evidence of this task's work (a no-op task passed on a script that was already
      there), so the caller must never let it close the task on its own. Decided by PATH: a part can
      be a folder of a larger repository, so "the task changed that repository" is not enough —
      with `worked` it is whether any changed path lies inside the place; without it, whether the
      place is inside (or holds) a repository the task changed.
    - A command is placed by the FIRST path it names (`node a.js --config package.json` is placed by
      a.js), and one that sets its own directory (`sets_its_own_directory`) is run as written.

    `run_command(cmd, cwd=…)` is called with `cwd` only for a repository other than the session's.
    """
    session_label = os.path.basename(_real(session_dir).rstrip(os.sep)) if session_dir else "."
    cache: dict = {}

    async def _where():
        if "v" not in cache:
            try:
                got = tuple(await elsewhere())
            except Exception:
                got = ([], [])
            changed, parts = (list(got[0] or []) if got else []), (got[1] if len(got) > 1 else [])
            # three-element answer: the paths the task changed, or None when they could not be
            # read; two elements (no list given): judged by the changed repositories instead
            cache["worked"] = got[2] if len(got) > 2 else ()
            cache["changed_roots"] = [root for _l, root in changed if root]
            cache["v"] = (
                changed,
                other_places(session_dir, changed),
                other_places(session_dir, [*changed, *(parts or [])]),
                any(session_dir and path_holds(root, session_dir) for _l, root in changed),
            )
        return cache["v"]

    async def _here(c):
        return (await run_checks([c], session_dir, run_command=run_command, http_get=http_get))["results"]

    async def _there(c, label, root):
        async def _in(cmd):
            return await run_command(cmd, cwd=root)
        res = (await run_checks([c], root, run_command=_in, http_get=http_get))["results"]
        for r in res:
            r["found_in"], r["cwd"] = label, root
            _mark_unchanged(r, label, root, "ran")
        return res

    def _mark_unchanged(r, label, root, verb):
        worked = cache.get("worked")
        if worked is None:
            # Unknown is not "unchanged": say what is known, and still never let it vouch.
            r["not_the_work"] = f"{verb} in {label}; this task's changes could not be read"
            return
        if worked != ():
            touched_here = any(path_holds(root, p) for p in worked if p)
        else:
            touched_here = any(path_holds(c, root) or path_holds(root, c)
                               for c in cache.get("changed_roots", []))
        if not touched_here:
            r["not_the_work"] = f"{verb} in {label}, which this task did not change"

    def _unjudged(c, why):
        cmd = (c.get("cmd") or c.get("command") or "").strip()
        return [{"type": c.get("type") or "command", "name": c.get("name") or "check",
                 "passed": None, "output": "", "command": cmd, "unjudged": True, "broken": why}]

    results: list[dict] = []
    for c in checks or []:
        t = c.get("type")
        if t == "file_exists":
            path = c.get("path", "")
            if _exists_in(session_dir, path):
                results += await _here(c)
                continue
            _changed, _others_changed, others, _ = await _where()
            if not others:
                results += await _here(c)
                continue
            hit = next(((label, root) for label, root in others if _exists_in(root, path)), None)
            if hit is not None:
                r = {"type": "file_exists", "name": c.get("name") or t, "passed": True,
                     "path": path, "found_in": hit[0], "cwd": hit[1], "output": f"found in {hit[0]}"}
                _mark_unchanged(r, hit[0], hit[1], "found")
                results.append(r)
            else:
                looked = ", ".join([session_label, *(label for label, _r in others)])
                results.append({"type": "file_exists", "name": c.get("name") or t, "passed": False,
                                "path": path, "output": f"missing: {path} (not in {looked})"})
        elif t == "command":
            cmd = (c.get("cmd") or c.get("command") or "").strip()
            # Placed by the first path it names: `--config package.json` is an argument, not where
            # the script it runs lives.
            refs = referenced_paths(cmd)[:1]
            # A command that moves itself (`cd api && test -f y.txt`, `git -C api …`) was written
            # from the session folder, and its paths are relative to where it goes: run as written.
            if not cmd or sets_its_own_directory(cmd) or (refs and _exists_in(session_dir, refs[0])):
                results += await _here(c)
                continue
            changed, others_changed, others, session_changed = await _where()
            if not others:
                results += await _here(c)
                continue
            if refs:
                hit = next(((label, root) for label, root in others
                            if _exists_in(root, refs[0])), None)
                if hit is not None:
                    results += await _there(c, *hit)
                else:
                    looked = ", ".join(label for label, _r in others)
                    # The session folder is named as a folder: it need not be a repository at all.
                    results += _unjudged(c, f"it runs {refs[0]}, which is neither in the session folder "
                                            f"({session_label}) nor in the other places of the project "
                                            f"looked in ({looked}), so where to run it is unknown")
            elif session_changed or not others_changed:
                results += await _here(c)
            elif len(others_changed) == 1:
                results += await _there(c, *others_changed[0])
            else:
                names = ", ".join(label for label, _r in others_changed)
                results += _unjudged(c, f"this task changed several repositories ({names}) and the "
                                        "command names no file that says which one it belongs to")
        else:
            results += await _here(c)
    ran = len(results)
    ok = all(r["passed"] for r in results) if ran else True
    return {"ok": ok, "ran": ran, "results": results}


#: Never searched for a project: they are full of other people's package.json files, or of the
#: output of the build we are trying to run.
# One skip set and one cap for every "the project is one folder down" lookup (glyph/project_dirs.py).
from glyph.project_dirs import MAX_SUBPROJECTS as _MAX_SUBPROJECTS, NOT_A_PROJECT as _NOT_A_PROJECT  # noqa: E402


def detect_project_checks(working_dir: str) -> list[dict]:
    """Auto-detected machine checks from the project. Absent tooling yields no check (NOT a fail).

    The project is not always AT the working directory. One real session worked in `llmtest/cc`
    while the app lived in `cc/global-front/`, so nothing was detected at all — which is why that
    plan's author wrote `cd global-front &&` into every check by hand, and why the children of a
    split, having no hand-written check, had no machine signal whatsoever.

    So when the root yields nothing, one level down is searched and the checks are run there. Only
    when the root yields nothing: a repository that has its own package.json behaves exactly as it
    did. One level, because a build three folders deep is the planner's job to name rather than a
    search's job to guess.
    """
    found = _checks_at(Path(working_dir)) if working_dir else []
    if found or not working_dir:
        return found
    try:
        children = sorted(p for p in Path(working_dir).iterdir()
                          if p.is_dir() and p.name not in _NOT_A_PROJECT and not p.name.startswith("."))
    except OSError:
        return found                     # a root that is gone or unreadable has nothing below it
    for sub in children:
        for c in _checks_at(sub):
            # `cd` rather than a cwd argument: these run through the same shell as a hand-written
            # check, and every hand-written one in that plan is spelled exactly this way.
            found.append({**c, "cmd": f"cd {sub.name} && {c['cmd']}",
                          "name": f"{c['name']} ({sub.name})"})
        if len({n["name"].rsplit("(", 1)[-1] for n in found}) >= _MAX_SUBPROJECTS:
            break
    return found


def detect_project_checks_for(roots: dict[str, str]) -> list[dict]:
    """The detected checks of every repository the work touched, each stamped with its part and the
    directory it runs in.

    `detect_project_checks` answers for ONE directory, which is the session's working directory —
    one place for a whole run. A task that changed two repositories had one side's suite decide
    while the other never ran, and a suite that never ran must never read as a pass.

    A part with nothing detectable contributes no check. That is already the rule for a single
    repository, and it stays a rule about ABSENCE: the caller is responsible for not letting an
    empty list read as a green one.

    **The command carries the directory; `cwd` does not.** `run_checks` runs a `command` check
    through the session-bound `run_command(cmd)` and reads `working_dir` only for `file_exists` and
    `file_contains` — it has never looked at `cwd`. A check stamped with a directory nothing honours
    would run part B's suite inside part A and come back green, which is the worst available answer.
    So the directory is baked into the command with `cd`, exactly the way `detect_project_checks`
    already reaches one level down, and the same way every hand-written check in that plan is
    spelled. `part` and `cwd` stay on the dict: they are the attribution — which repository this
    check speaks for — and no correctness depends on a caller reading them.

    The one exception is the case that must not change: a single unnamed repository IS the session's
    working directory, today's behaviour exactly, and its checks are handed back untouched (§2.2).
    """
    out: list[dict] = []
    roots_with_a_directory = [(p, r) for p, r in sorted((roots or {}).items()) if r]
    bare = len(roots_with_a_directory) == 1 and roots_with_a_directory[0][0] == ""
    for part, root in roots_with_a_directory:
        for c in detect_project_checks(root):
            cmd = (c.get("cmd") or "").strip()
            addressed = f"cd {shlex.quote(root)} && {cmd}" if cmd and not bare else None
            out.append({**c, "part": part, "cwd": root,
                        **({"cmd": addressed} if addressed else {})})
    return out



def _checks_at(base: Path) -> list[dict]:
    """The checks one directory offers, judged only by what is IN it."""
    checks: list[dict] = []
    try:
        if not base.is_dir():
            return checks
    except OSError:
        return checks
    pkg = base / "package.json"
    if pkg.is_file():
        try:
            scripts = (json.loads(pkg.read_text(encoding="utf-8")).get("scripts") or {})
        except (ValueError, OSError):
            scripts = {}
        # `npm init`'s placeholder is not a test suite: it exits 1 on every tree, before and after.
        has_test = "test" in scripts and "no test specified" not in str(scripts["test"])
        for name in ("test", "lint"):
            if name in scripts and (name != "test" or has_test):
                cmd = "npm test" if name == "test" else f"npm run {name}"
                checks.append({"type": "command", "cmd": cmd, "name": f"npm {name}"})
        # A project's own suite is not always called "test". One plan built a game whose sub-agents
        # wrote thirteen acceptance suites and a `verify:all` that runs them — and the gate never
        # ran it, because it only knew `test`: all thirteen tasks were judged by `npm run build`,
        # which proves the code compiles and nothing about whether the menu opens. So when there is
        # no `test`, a script that names itself the whole suite stands in for it. First match only,
        # and only suite names: watch/dev/serve never exit, and a formatter is not a test.
        if not has_test:
            for name in ("test:all", "verify:all", "verify", "tests"):
                if name in scripts:
                    checks.append({"type": "command", "cmd": f"npm run {name}", "name": f"npm {name}"})
                    break
        # The compile step is not always called "build" — Laravel Mix names it "production", other
        # projects "compile" or "typecheck". Only "build" was recognised, so those projects had no
        # build check at all and a dependency pin forcing a major version through the tree was
        # delivered without anything ever compiling it. First match only: the aliases are usually
        # each other, and running two builds costs the gate a second full compile. Watch/dev/serve
        # scripts are deliberately absent — they never exit.
        for name in ("build", "production", "compile", "typecheck", "prod"):
            if name in scripts:
                checks.append({"type": "command", "cmd": f"npm run {name}", "name": f"npm {name}"})
                break
    tests_dir = base / "tests"
    # pytest only on PYTHON markers: a JS repo with a tests/ dir of .spec.ts files used to get
    # `pytest -q`, whose guaranteed both-red result became a laundering pseudo-pass upstream
    has_py = ((base / "pyproject.toml").is_file()
              or (tests_dir / "conftest.py").is_file()
              or (tests_dir.is_dir() and any(tests_dir.glob("*.py"))))
    if has_py:
        checks.append({"type": "command", "cmd": "pytest -q", "name": "pytest"})
    checks.extend(_php_checks(base))
    return checks



#: PHP static analysers, as (binary, config files, argument). Both are opt-in by the project: the
#: config file has to be there, so a repository that never adopted one is not suddenly judged by it.
_PHP_ANALYSERS = (
    ("phpstan", ("phpstan.neon", "phpstan.neon.dist", "phpstan.dist.neon"), "analyse --no-progress"),
    ("psalm", ("psalm.xml", "psalm.xml.dist"), "--no-progress"),
)


def _bind_target(vol, base_names=(".", "./")) -> str:
    """The container path a volume entry mounts the project root at, or "". Handles both the short
    form (`.:/application`, with an optional `:cached`-style mode) and the long mapping form."""
    if isinstance(vol, str):
        bits = vol.split(":")
        if len(bits) >= 2 and bits[0].strip() in base_names:
            return bits[1].strip()
        return ""
    if isinstance(vol, dict) and str(vol.get("source", "")).strip() in base_names:
        return str(vol.get("target", "")).strip()
    return ""


def _looks_php(name: str, conf: dict) -> bool:
    """Only the word `php`, in the service name, its image, or its build context. Deliberately narrow:
    `webserver` in a Laravel stack mounts the very same code and runs nginx, so a looser rule would
    send the suite to a container with no PHP in it."""
    build = conf.get("build")
    ctx = build if isinstance(build, str) else (build or {}).get("context", "") if isinstance(build, dict) else ""
    return "php" in f"{name} {conf.get('image', '')} {ctx}".lower()


def compose_php_service(base: Path) -> tuple[str, str] | None:
    """`(service, working directory)` for the container the project's PHP actually runs in, else None.

    A repository that describes its runtime in a compose file has said where its code runs, and the
    host is not it. That is not a preference — on the board that prompted this, the host had PHP 8.3
    while the container (and production) had 7.4, so the host run died in a vendored file it could
    not parse and reported a failure that had nothing to do with the project. The container answered
    honestly. Running the suite anywhere else measures the developer's laptop.

    The service must both mount the project root — otherwise the code under test is not in it — and
    look like PHP. First match in file order, so the answer is stable.
    """
    from glyph.devenv.plan import COMPOSE_FILES        # one answer to "what is a compose file"

    compose = next((base / n for n in COMPOSE_FILES if (base / n).is_file()), None)
    if compose is None:
        return None
    try:
        import yaml
        services = (yaml.safe_load(compose.read_text(encoding="utf-8")) or {}).get("services") or {}
    except Exception:
        return None
    if not isinstance(services, dict):
        return None
    for name, conf in services.items():
        if not isinstance(conf, dict) or not _looks_php(str(name), conf):
            continue
        for vol in (conf.get("volumes") or []):
            target = _bind_target(vol)
            if target:
                return str(name), target
    return None


def _php_checks(base: Path) -> list[dict]:
    """PHP's test and analysis commands.

    Without this a Laravel repository was detected as having exactly one check — `npm run production`,
    from the asset pipeline in its package.json — so `_test_checks` came back empty, the gate's suite
    layer passed having run nothing, and the test-counterfactual returned "unknown" instead of
    judging. On a real board that meant 70 delivered fixes whose `judged_by` never once contained
    `suite`, and a pile of PHPUnit files written by those fixes that had never been executed at all.

    Every command here requires its RUNNER to be present on disk, not merely mentioned in a manifest.
    A check that cannot run fails identically to a check that failed, and this function's contract is
    that absent tooling yields no check rather than a false red.
    """
    out: list[dict] = []
    if not (base / "composer.json").is_file():
        return out
    vendor_bin = base / "vendor" / "bin"
    # Where these commands run. `exec` needs the stack up, and that is the right failure: a suite that
    # cannot run says so, and the gate's baseline measurement on the untouched tree already drops a
    # layer that was red before the fix — so a stopped stack costs the suite layer, exactly as it did
    # when nothing was detected at all, rather than rejecting fixes.
    svc = compose_php_service(base)
    prefix = f"docker compose exec -T -w {svc[1]} {svc[0]} " if svc else ""

    # The suite. Pest first: a Pest project also ships vendor/bin/phpunit, and running phpunit
    # directly there executes the tests through the wrong front end. `phpunit.xml` (or .dist) is
    # required by both — without a configuration phpunit exits non-zero having run nothing, which
    # would read as a failing suite on every fix.
    has_config = any((base / n).is_file() for n in ("phpunit.xml", "phpunit.xml.dist"))
    if has_config and (vendor_bin / "pest").is_file():
        out.append({"type": "command", "cmd": prefix + "php vendor/bin/pest", "name": "pest tests"})
    elif has_config and (vendor_bin / "phpunit").is_file():
        out.append({"type": "command", "cmd": prefix + "php vendor/bin/phpunit", "name": "phpunit tests"})
    elif (base / "artisan").is_file() and (base / "vendor" / "autoload.php").is_file():
        # Laravel's own runner, which brings its own configuration when the project has none of its
        # own. `php artisan test` exists from Laravel 7; on an older one the command is absent and
        # exits non-zero, so it is the last resort rather than the first choice.
        out.append({"type": "command", "cmd": prefix + "php artisan test", "name": "artisan test"})

    # Analysis — PHP's answer to a typecheck, and the layer that catches a fix which keeps the tests
    # green while breaking a type. Named without the word "test" on purpose: the gate splits test
    # from build checks on that word, and these belong to the build side.
    for binary, configs, args in _PHP_ANALYSERS:
        if (vendor_bin / binary).is_file() and any((base / c).is_file() for c in configs):
            out.append({"type": "command", "cmd": f"{prefix}php vendor/bin/{binary} {args}", "name": binary})
    return out


def shape_output(out: str, limit: int = 2000) -> str:
    """Check output a person and a model can read: every line capped at 240, the tail kept, and the
    last error with the lines that say where it happened kept even when the tail would drop it. One
    check printed 464,436 characters of one JSON line; the stored tail was all coordinates, and the
    project lead told the person the script had "echoed geometry instead of writing the files"."""
    from glyph.tools.captured import shape_tail
    return shape_tail(out, limit=limit, line_cap=240)


# ---- A check that cannot run ------------------------------------------------------------------
#
# A check is a command a planner wrote, and it can be wrong in a way that fails on EVERY tree. One
# plan's check did `require('./src/data/geo/countries.geojson')` — Node compiles an unknown extension
# as JavaScript — and blocked a task that had produced a correct 174-country file, three attempts
# and seventy minutes running.
#
# The first version of this read the failure's OUTPUT for signs and guessed. An adversarial review
# confirmed 27 ways that was wrong: JSON.parse of a truncated file the work wrote, a traceback from
# the project's own module, a tool the project forgot to install, an npm script's inline node — all
# named "the check's fault", and with verification off every one of them became `done`. So every
# rule below is decided by the CHECK'S OWN COMMAND TEXT, something the work cannot write, and the
# output only confirms that the failure is the one that text predicts:
#
#   · the shell cannot parse the (one-line) command line at all (`/bin/sh -n`);
#   · an inline `node -e` / `python -c` script does not compile — compiled here, on its own — and it
#     is not a fallback that only runs after something else failed (`a || node -e …`);
#   · a plain `node -e` whose own literals `require()` a DATA file (by extension, or content that is
#     strict JSON), the error is Node compiling exactly that file as JavaScript, and nothing else
#     could have taught Node that extension (no NODE_OPTIONS, no project module loaded, no hook).
#
# And whatever the reason, a check that could not run never approves anything by itself: it hands
# the task to the verifier, and with no verifier it blocks. Being wrong about a check costs a
# verification, never a false "done".
#
# Anything else stays a real failure: a missing program (the task may have been meant to install
# it), a ReferenceError or NameError (the work may have been meant to define it), a module-format
# mix (the project's file may be the wrong format).

_ERROR_HEAD = re.compile(r"^(SyntaxError|ReferenceError|TypeError|IndentationError|TabError)\b")
_SH_SYNTAX_HINT = re.compile(r"unexpected EOF while looking for matching|[Ss]yntax error|"
                             r"Unterminated quoted string")
#: Data formats by name. Node compiles an unknown extension as JavaScript, so an extension alone
#: says nothing about the content — an Apps Script `Code.gs` or a `.es6` file IS JavaScript, and its
#: SyntaxError is the work's. Only these (or content that is strict JSON) count as data.
_DATA_EXTS = {".geojson", ".topojson", ".csv", ".tsv", ".txt", ".md", ".markdown", ".yaml", ".yml",
              ".xml", ".svg", ".html", ".htm", ".toml", ".ini", ".jsonl", ".ndjson", ".gpx", ".kml"}
#: The whole command must be a plain node eval, reached at most through `cd <dir> &&`. Anything else
#: — NODE_OPTIONS=…, env, npx, a loader flag in any position — could have taught Node the extension.
_PLAIN_NODE_EVAL = re.compile(
    r"""^\s*(?:cd\s+[^\s;&|<>()$`'"]+\s*&&\s*)*(?:node|nodejs)\s+(?:--input-type=commonjs\s+)?(?:-e|--eval|-p|--print)(?:\s|=)""")
#: Code in the check that could register a loader for an extension.
_HOOK_WORDS = re.compile(r"\bimport\b|\beval\b|\bFunction\b|_extensions|\bextensions\b|\bregister\b|\bdlopen\b")
_REQUIRE_LITERAL = re.compile(r"""\brequire\(\s*\\?(['"])([^'"$`\\]+)\\?\1\s*\)""")
_OPERATORS = {"&&", "||", ";", "|", "&", "(", ")", ";;", "|&"}


def _last_error(lines: list[str]) -> tuple[int | None, str]:
    """The last error line — a runtime prints one uncaught error right before it exits."""
    for i in range(len(lines) - 1, -1, -1):
        s = lines[i].strip()
        if _ERROR_HEAD.match(s):
            return i, s
    return None, ""


def _node_where(lines: list[str], idx: int) -> str:
    """The `where:line` header Node prints above an uncaught error (header, source line, caret,
    an optional hint, a blank line), or ""."""
    for j in range(idx - 1, max(-1, idx - 7), -1):
        if re.match(r"^\s*\^+\s*$", lines[j]):
            return lines[j - 2].strip() if j >= 2 else ""
    return ""


def _shell_active(cmd: str) -> bool:
    """Would /bin/sh rewrite part of this command line — a `$` or a backtick outside single quotes,
    or a backslash-newline? Then a Python split of it is not what the program received."""
    quote, i = "", 0
    while i < len(cmd):
        ch = cmd[i]
        if quote == "'":
            if ch == "'":
                quote = ""
        elif ch in "$`":
            return True
        elif ch == "\\":
            if cmd[i + 1:i + 2] == "\n":
                return True
            i += 1                        # the escaped character is taken literally
        elif ch == '"':
            quote = "" if quote == '"' else '"'
        elif ch == "'" and not quote:
            quote = "'"
        i += 1
    return False


def _inline_scripts(cmd: str) -> list[tuple[str, str, bool]]:
    """The inline script the check's own command line hands an interpreter as its LAST step:
    `(<step> &&)* <node|python> [flags] -e|-c <script> [args]` — no fallback after `||`, no second
    line, no step (`uv run`, `. venv/bin/activate`, `export PATH=…`) that could change which
    interpreter ran. [(interpreter, script, is_es_module)] or []."""
    import shlex
    if not cmd or "\n" in cmd.strip() or _shell_active(cmd):
        return []
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:
        return []
    # Skip earlier steps joined by `&&` — the script only runs if they succeeded, so its failure is
    # its own — unless a step could change WHICH interpreter runs or how.
    i = 0
    while "&&" in toks[i:]:
        k = toks.index("&&", i)
        step = toks[i:k]
        if any(t in _OPERATORS for t in step) or any(
                t in (".", "source", "export", "env", "exec", "nvm", "pyenv", "conda", "uv", "poetry",
                      "pipenv", "volta", "asdf", "npx", "pnpm", "yarn", "docker") or "=" in t or "activate" in t
                for t in step):
            return []
        i = k + 1
    if i >= len(toks):
        return []
    tok = toks[i]
    base = tok.rsplit("/", 1)[-1]
    relative = "/" in tok and not tok.startswith("/")     # which one ran would depend on the cwd
    is_node = base in ("node", "nodejs") and not relative
    is_py = bool(re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", base)) and not relative
    if not (is_node or is_py):
        return []
    module, j, script = False, i + 1, None
    while j < len(toks):
        t = toks[j]
        if t in _OPERATORS:
            return []
        if is_node and t == "--input-type=module":
            module = True
        elif is_node and t.startswith(("--eval=", "--print=")):
            script, j = t.split("=", 1)[1], j + 1
            break
        elif (is_node and t in ("-e", "--eval", "-p", "--print")) or (is_py and t == "-c"):
            if j + 1 >= len(toks):
                return []
            script, j = toks[j + 1], j + 2
            break
        elif not t.startswith("-"):
            return []                     # a script file or subcommand: nothing inline
        j += 1
    if script is None or any(t in _OPERATORS for t in toks[j:]):
        return []
    return [(tok, script, module)]


def _does_not_compile(interpreter: str, script: str, module: bool) -> bool:
    """True when the interpreter itself refuses to compile `script` — nothing of the work involved."""
    import shutil
    import subprocess
    import tempfile
    exe = shutil.which(interpreter)
    if not exe:
        return False
    base = interpreter.rsplit("/", 1)[-1]
    try:
        if base.startswith("python"):
            r = subprocess.run([exe, "-c", "import sys\ncompile(sys.stdin.read(), '<string>', 'exec')"],
                               input=script, capture_output=True, text=True, timeout=10)
            return r.returncode != 0 and bool(re.search(r"(SyntaxError|IndentationError|TabError)\b", r.stderr))
        # `node -e` decides CommonJS or ES module by itself; a script is only broken if it compiles
        # as neither (or not as the module it was declared to be).
        with tempfile.TemporaryDirectory() as d:
            kinds = [".mjs"] if module else [".cjs", ".mjs"]
            for ext in kinds:
                path = os.path.join(d, "check" + ext)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(script)
                r = subprocess.run([exe, "--check", path], capture_output=True, text=True, timeout=10)
                if r.returncode == 0:
                    return False
            return True
    except (OSError, subprocess.SubprocessError):
        return False


def _unparseable_command(code: int | None, out: str, cmd: str) -> str:
    """The shell's own parse error for the check's command line (nothing in it ran), or ""."""
    import subprocess
    if code != 2 or not cmd or "\n" in cmd.strip() or not _SH_SYNTAX_HINT.search(out or ""):
        return ""                 # a later line of a multi-line command parses only after earlier ones ran
    try:
        r = subprocess.run(["/bin/sh", "-n", "-c", cmd], capture_output=True, text=True, timeout=5,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    if r.returncode == 0:
        return ""                 # the line parses: the syntax error came from something it ran
    return next((ln.strip() for ln in (r.stderr or "").splitlines() if ln.strip()), "syntax error")


def _json_verdict(path: str) -> str:
    """"valid" when the file is strict JSON (what JSON.parse accepts), "broken" when it is JSON-shaped
    or JSON by extension and does not parse, "" when it is not JSON or cannot be read."""
    def _no_constants(name):
        raise ValueError(f"{name} is not JSON")
    try:
        if os.path.getsize(path) > 256_000_000:
            return ""
        raw = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    jsonish = raw.lstrip()[:1] in ("{", "[") or Path(path).suffix.lower() in (".geojson", ".topojson")
    try:
        json.loads(raw, parse_constant=_no_constants)
        return "valid"
    except ValueError:
        return "broken" if jsonish else ""


def _required_data_file(lines: list[str], idx: int, error: str, cmd: str) -> str:
    """The data file the check's own command require()s, when this error is Node compiling exactly
    that file as JavaScript. "" otherwise."""
    if not error.startswith(("SyntaxError", "ReferenceError")):
        return ""
    if (os.environ.get("NODE_OPTIONS", "").strip() or not _PLAIN_NODE_EVAL.match(cmd or "")
            or _HOOK_WORDS.search(cmd or "")):
        return ""                 # something other than the check's literals could have loaded a hook
    where = re.match(r"^(/.+?|[A-Za-z]:\\.+?):\d+$", _node_where(lines, idx))
    if not where:
        return ""                 # `[eval]:1`, `<anonymous_script>:1`, `node:internal…`: not a file
    path = where.group(1)
    ext = Path(path).suffix.lower()
    if not ext:
        return ""
    lits = [lit for _q, lit in _REQUIRE_LITERAL.findall(cmd or "")]
    # every require in the command must be one of these literals, and none may load project code
    if len(re.findall(r"\brequire\b", cmd or "")) != len(lits):
        return ""                 # require.resolve, require(variable), a template literal: unknowable
    for lit in lits:
        lext = Path(lit).suffix.lower()
        if lit.startswith((".", "/")) and (not lext or lext in (".js", ".cjs", ".mjs", ".ts", ".cts", ".mts",
                                                                  ".jsx", ".tsx", ".node")):
            return ""             # a project module ran first: it may have registered the extension
    norm = path.replace("\\", "/")
    if not any(norm.endswith("/" + re.sub(r"^(?:\.\.?/)+", "", lit).lstrip("/")) for lit in lits):
        return ""                 # the check does not name this file: the project loaded it
    frames = [ln.strip() for ln in lines[idx + 1:] if ln.strip().startswith("at ")]
    for k, fr in enumerate(frames):
        if fr.startswith("at require (") and k + 1 < len(frames):
            if re.search(r"\((?:/|[A-Za-z]:\\|file://)[^)]*:\d+:\d+\)$|^at (?:/|file://)", frames[k + 1]):
                return ""         # a file on disk called require(): the project did the loading
            break
    verdict = _json_verdict(path)
    if verdict == "broken":
        return ""                 # the file itself is broken: a real failure of the work
    is_data = ext in _DATA_EXTS or (verdict == "valid" and error.startswith("SyntaxError"))
    if not is_data:
        return ""                 # its content may be JavaScript (Code.gs, .es6): its error is the work's
    if error.startswith("ReferenceError") and ext not in _DATA_EXTS:
        return ""
    return path.rsplit("/", 1)[-1]


#: A stack frame inside an inline `node -e` script.
_EVAL_FRAME = re.compile(r"^at (?:async )?(?:[^()]*\()?(?:\[eval\d*\]|file://.*/\[eval\d*\]):\d+:\d+\)?$")
_PY_COMPILE_HEAD = re.compile(r'^\s*File "<string>", line \d+\s*$')


def _py_inline_compile_error(lines: list[str], idx: int) -> bool:
    """CPython refused to compile the `-c` script itself: `File "<string>", line N` (no `, in` — that
    would be a frame of a RUNNING script), then source and caret, and no traceback above it. A
    SyntaxError from a module the script imported always comes under `Traceback …` and a frame."""
    for j in range(idx - 1, max(-1, idx - 5), -1):
        if _PY_COMPILE_HEAD.match(lines[j]):
            return not any(ln.startswith("Traceback (most recent call last)") for ln in lines[:j])
    return False


def broken_check(code: int | None, out: str, cmd: str = "") -> str:
    """Why this failing check could not test anything — or "" when its failure is real signal.
    Every reason is decided by the check's own command text (see the section comment above)."""
    if code in (0, None):
        return ""
    text = out or ""
    parse = _unparseable_command(code, text, cmd)
    if parse:
        return f"the check's command line does not parse, so nothing in it ran ({parse})"
    lines = text.splitlines()
    idx, error = _last_error(lines)
    if idx is None:
        return ""
    if error.startswith(("SyntaxError", "IndentationError", "TabError")):
        where = _node_where(lines, idx)
        py_inline = _py_inline_compile_error(lines, idx)
        node_inline = bool(re.match(r"^(?:\[eval\d*\]|file://.*/\[eval\d*\]):\d+$", where))
        if node_inline and any(_EVAL_FRAME.match(ln.strip()) for ln in lines[idx + 1:]):
            # a frame inside the inline script means it was RUNNING when it threw (new RegExp on the
            # work's pattern, BigInt of the work's string) — so it compiled
            node_inline = False
        if py_inline or node_inline:
            for interpreter, script, module in _inline_scripts(cmd):
                is_py = interpreter.rsplit("/", 1)[-1].startswith("python")
                if is_py == py_inline and _does_not_compile(interpreter, script, module):
                    return f"the check's own inline script does not compile ({error})"
    name = _required_data_file(lines, idx, error, cmd)
    if name:
        return (f"the check loads `{name}` with require(), which makes Node compile the data file as "
                f"JavaScript ({error})")
    return ""


#: Starts the note the verifier gets about checks that could not run. The verifier caps the
#: acceptance at 1,000 characters; this section has its own bound (see `_make_verifier`).
BROKEN_CHECKS_HEADER = "The planner's machine check(s) for this task could not run"


def acceptance_with_broken_checks(acceptance: str, broken: list[dict]) -> str:
    """The acceptance the verifier judges, told which of the planner's checks could not run and why —
    so it neither trusts them nor re-runs the same command and reads its failure as the work's."""
    if not broken:
        return acceptance

    def _lines(rows):
        out = []
        for r in rows:
            c = r.get("command") or r.get("name") or ""
            c = c if len(c) <= 160 else c[:160] + "…"
            out.append(f"- {r['broken']} (check: `{c}`)")
        return "\n".join(out)

    failed = [r for r in broken if not r.get("unjudged")]
    unjudged = [r for r in broken if r.get("unjudged")]
    text = acceptance or ""
    if failed:
        text = ((text + "\n\n" if text else "") + BROKEN_CHECKS_HEADER +
                " as written — each failed in a way that points at the check itself, so its result was "
                "not used either way. Unchanged it would fail the same way. Judge the acceptance "
                "directly: inspect the files and run your own commands (a corrected form of the check "
                "is fine):\n" + _lines(failed))
    if unjudged:
        # Not a check that failed: one Glyph did not run, because nothing said where it belongs.
        text = ((text + "\n\n" if text else "") + UNJUDGED_CHECKS_HEADER +
                " — it was not run, so it says nothing either way. Judge the acceptance directly, in "
                "the repository where the work is:\n" + _lines(unjudged))
    return text


async def run_checks(checks, working_dir, *, run_command, http_get):
    """Run each check. run_command(cmd)->(exit_code, output); http_get(url)->status|None.
    Returns {"ok", "ran", "results":[{"name","passed","output"}]}. ran==0 → ok True (nothing to check)."""
    base = Path(working_dir or ".")
    results: list[dict] = []
    for c in checks or []:
        t = c.get("type")
        name = c.get("name") or t or "check"
        if t == "command":
            # Accept both keys: auto-detected checks use "cmd"; model-written checks (per the skills)
            # use "command". A missing/empty command must NOT trivially pass (that silently hollowed out
            # per-task verification and produced false "done").
            cmd = (c.get("cmd") or c.get("command") or "").strip()
            if not cmd:
                results.append({"type": "command", "name": name, "passed": False,
                                "output": "no command given for this check", "command": ""})
                continue
            code, out = await run_command(cmd)
            # compiling a script or parsing the line spawns processes: off the event loop
            broken = await asyncio.to_thread(broken_check, code, out, cmd) if code != 0 else ""
            # A check that could not run is neither a pass nor a failure of the work: passed=None,
            # the same three-state a skipped regression uses, with the reason beside it.
            results.append({"type": "command", "name": name, "passed": None if broken else code == 0,
                            # the command every time: a result that names only the check cannot be
                            # opened to see what ran
                            "output": shape_output(out), "command": cmd, **({"broken": broken} if broken else {})})
        elif t == "file_exists":
            ok = (base / c.get("path", "")).exists()
            results.append({"type": "file_exists", "name": name, "passed": ok, "path": c.get("path", ""),
                            "output": "" if ok else f"missing: {c.get('path')}"})
        elif t == "file_contains":
            try:
                ok = c.get("text", "") in (base / c.get("path", "")).read_text(encoding="utf-8")
                out = "" if ok else f"'{c.get('text')}' not found in {c.get('path')}"
            except (OSError, UnicodeDecodeError):
                ok, out = False, f"could not read {c.get('path')}"
            results.append({"type": "file_contains", "name": name, "passed": ok, "path": c.get("path", ""), "output": out})
        elif t == "http_ok":
            status = await http_get(c.get("url", ""))
            ok = status is not None and 200 <= status < 300
            results.append({"type": "http_ok", "name": name, "passed": ok, "url": c.get("url", ""),
                            "output": "" if ok else f"{c.get('url')} → {status or 'no connection'}"})
        # unknown check types are skipped (not a failure)
    ran = len(results)
    ok = all(r["passed"] for r in results) if ran else True
    return {"ok": ok, "ran": ran, "results": results}


async def run_project_regression(commands, *, run_after, run_baseline):
    """commands: [{cmd, name}]. run_after(cmd)->(code,out); run_baseline(cmd)->(code,out)|None.
    A command failing AFTER is a regression ONLY if it PASSED on baseline (green->red). If
    run_baseline returns None (no baseline establishable) a failure is NOT a regression (can't
    attribute it to this task) and does not block. Returns {ok, ran, results:[{name,passed,output}]}."""
    results = []
    for c in commands or []:
        name = c.get("name") or c.get("cmd")
        code, out = await run_after(c.get("cmd", ""))
        if code == 0:
            results.append({"type": "command", "name": name, "command": c.get("cmd", ""), "passed": True, "output": ""}); continue
        base = await run_baseline(c.get("cmd", ""))
        if base is None:
            # THREE-STATE: passed=None. It used to be True — which made "no baseline" count as a
            # PASSING functional check in accept_verdict, demoting genuine structural failures
            # (missing declared output file) to warnings. A permanently red build made every leaf
            # unfailable. A skip must neither block nor vouch.
            results.append({"type": "command", "name": name, "command": c.get("cmd", ""), "passed": None, "output": "(skipped: no baseline — cannot attribute the failure to this task)"})
        elif base[0] == 0:
            results.append({"type": "command", "name": name, "command": c.get("cmd", ""), "passed": False, "output": f"REGRESSION (passed on baseline, failing now):\n{shape_output(out)}"})
        else:
            results.append({"type": "command", "name": name, "command": c.get("cmd", ""), "passed": None, "output": "(skipped: also failed on baseline — pre-existing breakage, not this task's regression)"})
    ran = len(results)
    return {"ok": all(r["passed"] is not False for r in results) if ran else True, "ran": ran, "results": results}


_FUNCTIONAL = {"command", "http_ok"}
_STRUCTURAL = {"file_exists", "file_contains"}


def synthesized_smoke_should_fall_through(synthesized_smoke: bool, ex_out: dict, rg_out: dict) -> bool:
    """Return True when the ONLY check that ran was a synthesized smoke AND it failed.
    In that case the engine must not block on the smoke result — it falls through to the
    LLM verifier (or auto-passes when no verifier is configured).  Extracted from
    verify_leaf so the engine and tests share the exact same guard logic."""
    if not synthesized_smoke:
        return False
    if rg_out.get("ran", 0) != 0 or ex_out.get("ran", 0) != 1:
        return False
    smoke_result = ex_out["results"][0] if ex_out.get("results") else {}
    return not smoke_result.get("passed", True)


#: A runner whose command lives in a manifest: `npm run x` is only as independent as the
#: package.json that defines what `x` is.
#: Code that lives in the tree without being the project's own work.
_VENDORED = re.compile(r"(?:^|/)(?:node_modules|vendor|dist|build|\.vite|\.next|target|venv)/")
_MANIFEST_RUNNERS = (
    ("npm", "package.json"), ("pnpm", "package.json"), ("yarn", "package.json"),
    ("make", "makefile"), ("just", "justfile"), ("task", "taskfile.yml"),
    ("composer", "composer.json"), ("cargo", "cargo.toml"), ("go", "go.mod"),
    ("poetry", "pyproject.toml"), ("uv", "pyproject.toml"), ("rake", "rakefile"),
)


def self_authored(command: str, changed) -> str:
    """Why this check is not independent evidence of the task it just judged — "" when it is.

    Measured: m5-01's commit added `scripts/verify-war-terrain.mjs` AND the package.json entry that
    runs it. `npm run verify:all` then ran that script — against a stub rig, so it was green while
    nothing real was driven — and closed the task. Four more tasks did the same. A task that writes
    its own gate has marked its own homework.

    This never rejects anything BY ITSELF. A check a task wrote is still real, and a FAILURE is
    still a fact about the work (see `accept_verdict`). What it may no longer do is close the task,
    because closing it there is what silences the independent verifier — the only judge that opens
    the app. The verifier then decides, and a verifier that says no DOES block the leaf: this moves
    the decision, it does not remove it.

    A task that edited the manifest for an unrelated reason is caught too. That costs one
    verification and never a block, which is the cheap direction to be wrong in; the alternative is
    that editing package.json is a way to buy a gate that cannot fail.
    """
    cmd = command or ""
    if not cmd:
        return ""
    # Somebody else's code that happens to sit in the tree is not this task's work.
    paths = [p for p in (changed or []) if p and not _VENDORED.search(p)]
    for name in sorted({os.path.basename(p) for p in paths}, key=len, reverse=True):
        if len(name) <= 4:
            continue           # too short to tell a filename from a fragment of another word
        # It has to appear AS a path, not inside a longer one: `engine.py` must not match in
        # `test_engine.py`, and `run.js` must not match in `prerun.js`.
        if re.search(rf"(?:^|[\s'\"=`(/\\]){re.escape(name)}(?![\w.-])", cmd):
            return f"it runs {name}, which this task wrote"
    low = cmd.lower()
    manifests = {os.path.basename(p).lower() for p in paths}
    for runner, manifest in _MANIFEST_RUNNERS:
        if re.search(rf"(?<![\w-]){runner}(?![\w-])", low) and manifest in manifests:
            return f"its command is defined in {manifest}, which this task changed"
    return ""


def self_authored_check(result: dict, changed) -> str:
    """The same question for a whole check result, structural ones included.

    A `file_exists` on a file the task has just created is the purest form of marking your own
    homework — the task wrote the file, and the check asks whether the file is there — and judging
    only commands left that one closing leaves on its own.
    """
    path = (result or {}).get("path") or ""
    if path and any(p == path or p.endswith("/" + path.lstrip("./")) for p in (changed or []) if p):
        return f"it checks {path}, which this task wrote"
    return self_authored((result or {}).get("command") or (result or {}).get("name") or "", changed)


def unverified_container(node) -> str:
    """Why this container's OWN promise is not settled — "" when it is.

    A parent is marked done the moment its children are; nothing ran its checks or read its
    acceptance. Measured on m5-00: two declared checks, an empty record, and the ONLY place in the
    whole tree where the visible outcome was written down — "the terrain rises".

    Only a container that made a promise of its own is owed a judgement; most are grouping, and
    inventing a requirement from an empty node is exactly how a gate blocks finished work.

    Only the container's OWN record counts (results marked `container`): a leaf that was later split
    keeps its old leaf verdicts on the same node, and a self-graded pass from before the split
    settled the milestone. Then:
    - anything recorded that did not pass — a check or a verdict — leaves it unsettled;
    - a promise in PROSE is settled only by a verdict that held. A green command does not see a
      promise: the one real container that declared one ran `npm run build` under "a main menu
      overlays the running 3D scene";
    - with no prose, an independent passing check settles it, and declared structure that is there
      does too.
    """
    if not list(getattr(node, "children", None) or []):
        return ""                      # a leaf is judged by its own run, not here
    promised = (getattr(node, "acceptance", "") or "").strip()
    declared = list(getattr(node, "checks", None) or [])
    if not promised and not declared:
        return ""
    nid = getattr(node, "id", "?")
    # `checks` rows are bookkeeping (the declared checks were tried against this work and produced
    # nothing), never evidence: counted, they would settle a milestone nobody checked.
    own = [r for r in (getattr(node, "check_results", None) or [])
           if r.get("container") and r.get("type") != "checks"]
    if any(r.get("passed") is False for r in own):
        return (f"'{nid}' finished because its children did, but its own judgement did not hold "
                f"last time. What it promised: {promised or '(its declared checks)'}")
    if promised:
        if any(r.get("type") == "verdict" and r.get("passed") is True for r in own):
            return ""
        return (f"'{nid}' finished because its children did, but nothing has judged what it "
                f"promised: {promised}")
    machine = [r for r in own if r.get("type") in _FUNCTIONAL]
    if any(r.get("passed") is True and not not_independent(r) for r in machine):
        return ""
    if any(r.get("type") == "verdict" and r.get("passed") is True for r in own):
        return ""
    if own and not machine and not any(r.get("passed") is True and not_independent(r) for r in own):
        return ""                      # it only ever declared structure, and the structure is there
    what = ("its checks never ran" if not own
            else "a check that passed was written by the tasks under it")
    return f"'{nid}' finished because its children did, but {what}."


def accept_verdict(results, *, is_own=None):
    """Pass/fail over typed check results, plus whether anything INDEPENDENT vouched for the task.

    A failing FUNCTIONAL check (command/http/test) always blocks. A failing STRUCTURAL check
    (file_exists/file_contains — built from guessed paths) only blocks when no functional check
    passed (it's then the only signal); otherwise it's a warning.

    The third value is not a verdict: `False` means no check that EXERCISED the work passed without
    being one this task wrote itself, so the task is not rejected but nothing independent has vouched
    for it either — the caller sends it to the verifier instead of closing it there. A passing
    `file_exists` never vouches on its own: the file may have been there before the task began, and
    the rescue refuses to close on one too. (A milestone that declared nothing but structure is
    settled by that structure being there — unless the tasks under it wrote it.)

    `is_own(result) -> bool` is asked per result, never by name: two checks routinely share the name
    "command" (`run_checks` falls back to the type when the planner gave none), so a set of names
    let one flagged check condemn every other unnamed one — and a `file_exists` on a file the task
    just wrote is the purest self-grading there is, which a command-only test could not see.
    """
    own = is_own or (lambda _r: False)
    func = [r for r in results if r.get("type") in _FUNCTIONAL]
    struct = [r for r in results if r.get("type") in _STRUCTURAL]
    if any(r["passed"] is False for r in func):
        return False, [], True
    # passed=None (skipped: no/red baseline) must NOT vouch for the leaf — only a check that
    # actually ran green counts as signal, structural or functional.
    green = [r for r in results if r.get("passed") is True]
    func_passed = any(r["passed"] is True for r in func)
    independent = (not green) or any(not own(r) for r in green if r.get("type") in _FUNCTIONAL)
    warnings = []
    struct_failed = False
    for r in struct:
        if not r["passed"]:
            struct_failed = True
            warnings.append(f"structural check '{r.get('name')}' failed: {r.get('output','')}".strip())
    if struct_failed and not func_passed:
        return False, warnings, True
    if not independent:
        # Said as it is: a check the task wrote is "the task's own"; one that ran where the task
        # changed nothing is not — calling it the task's own was a false claim on the record.
        func_green = [r for r in green if r.get("type") in _FUNCTIONAL]
        elsewhere_only = bool(func_green) and all(
            r.get("not_the_work") and not r.get("self_authored") for r in func_green)
        mixed = any(r.get("not_the_work") and not r.get("self_authored") for r in func_green)
        if elsewhere_only:
            warnings.append("no check passed in a place this task changed — the ones that passed ran "
                            "where it changed nothing, so nothing independent has vouched for it")
        elif mixed:
            warnings.append("no check that exercised this work passed without being the task's own "
                            "or running where it changed nothing — nothing independent has vouched "
                            "for it")
        else:
            warnings.append("no check that exercised this work passed without being the task's own — "
                            "nothing independent has vouched for it")
    return True, warnings, independent


def format_results(outcome) -> str:
    lines = []
    for r in outcome.get("results", []):
        if r.get("unjudged"):
            lines.append(f"⚠ {r['name']} could not be judged — {r['broken']}")
            continue
        if r.get("broken"):
            lines.append(f"⚠ {r['name']} could not run — {r['broken']}")
            continue
        mark = "~" if r["passed"] is None else ("✓" if r["passed"] else "✗")
        line = f"{mark} {r['name']}"
        if r.get("found_in"):
            # a check read out of prose, resolved to another repository: say where, every time
            line += (f" — found in {r['found_in']}" if r.get("type") == "file_exists"
                     else f" — ran in {r['found_in']}")
        if r.get("output") and r["passed"] is not True:
            line += f": {r['output']}"
        lines.append(line)
    return "\n".join(lines)
