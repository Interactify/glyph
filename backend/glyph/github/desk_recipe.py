"""How a repository is set up, as a recipe: the versions and commands its own files name.

A model writes the recipe (github/desk_setup.py), because only reading a README tells what it says. Code
decides everything else here: what a recipe may contain (`problems`), that the copy has it (`install`),
and whether it works, which means the repository's tests ran (`prove`).

1/1 2027: the desk guessed instead. First its copies had no environment and every test "failed"; then it
took the newest Python on the machine, which a dependency had no build for. The README said both which
Python and that a browser had to be installed."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

STEP_TIMEOUT_S = int(os.environ.get("GLYPH_SETUP_STEP_TIMEOUT_S", "1200"))


class Source(BaseModel):
    what: str = Field(..., description="Only the name and version the repository asks for: 'Python 3.11', 'PHP 8.3'.")
    file: str = Field(..., description="The file in the repository that says so.")
    quote: str = Field(..., description="The words in that file, copied exactly.")


class Step(BaseModel):
    cmd: str = Field(..., description="One command, as typed in a shell.")
    cwd: str = Field(default="", description="The folder it runs in, relative to the repository root.")


class Recipe(BaseModel):
    versions: list[Source] = Field(default_factory=list)
    install: list[Step] = Field(default_factory=list)
    build: list[Step] = Field(default_factory=list)
    path: list[str] = Field(default_factory=list)
    missing: list[Source] = Field(default_factory=list)


@dataclass
class SetupProof:
    ok: bool
    passed: int = 0
    failed: int = 0
    failing: list[str] = field(default_factory=list)
    why: str = ""                   # not ok: what stopped it; ok: a suite that gave no result
    no_tests: bool = False
    uncounted: list[str] = field(default_factory=list)      # checks that passed and name no number


# ---- what a recipe may do -------------------------------------------------------------------------

def tools_dir() -> str:
    """Where a toolchain the repository's own tools download goes: Glyph's folder, not the person's."""
    from glyph import config
    return os.path.join(config.GLYPH_HOME, "desk", "_tools")


def tools_env() -> dict[str, str]:
    base = tools_dir()
    return {"UV_PYTHON_INSTALL_DIR": os.path.join(base, "python"),
            "PLAYWRIGHT_BROWSERS_PATH": os.path.join(base, "playwright"),
            "PUPPETEER_CACHE_DIR": os.path.join(base, "puppeteer"),
            "CYPRESS_CACHE_FOLDER": os.path.join(base, "cypress"),
            "COREPACK_HOME": os.path.join(base, "corepack")}


_SYSTEM = {"sudo", "su", "doas", "brew", "port", "apt", "apt-get", "aptitude", "yum", "dnf", "pacman", "apk", "zypper",
           "snap", "launchctl", "systemctl", "service", "docker", "docker-compose", "podman"}
#: Version managers keep their versions in the person's home. One that is installed may be used.
_MANAGERS = {"nvm", "fnm", "n", "volta", "pyenv", "rbenv", "phpenv", "asdf", "mise", "rvm", "sdk", "rustup", "corepack"}
_ADDS = {"install", "i", "enable", "add", "use", "global", "default", "upgrade", "update", "uninstall", "alias"}
_SHELLS = {"sh", "bash", "zsh", "dash"}
_PREFIXES = {"env", "command", "exec", "time", "nohup", "nice", "xargs", "then", "do", "else", "if", "while", "!", "{"}
_WRITERS = {"rm", "mv", "cp", "ln", "mkdir", "touch", "tee", "install", "rsync", "chmod", "chown"}
_LAST_ARG = {"cp", "ln", "rsync", "install"}          # the others write to every path they name


def _inside(path: str, root: str) -> bool:
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root + os.sep)


def _may_write(target: str, cwd: str, root: str) -> bool:
    target = os.path.expanduser(target.replace("${HOME}", "~").replace("$HOME", "~"))
    if target.startswith("$"):
        return True                                   # a variable: nothing to judge it by
    full = os.path.normpath(os.path.join(cwd, target))
    return full.startswith("/dev/") or any(
        _inside(full, r) for r in (root, tools_dir(), tempfile.gettempdir(), "/tmp"))


def _global_install(program: str, args: list[str]) -> bool:
    words = [a for a in args if not a.startswith("-")]
    if program in ("npm", "pnpm") and ({"-g", "--global"} & set(args)):
        return True
    if program in ("yarn", "composer") and words[:1] == ["global"]:
        return True
    return ("pip" in (program, *words) or program.startswith("pip")) and bool(
        {"--user", "--break-system-packages", "--system"} & set(args))


def refused(cmd: str, root: str, cwd: str = "") -> str:
    """Why this command may not be part of a setup, or "". It reads the command; it is not a sandbox — a
    package's own install script can still write where the person can, as `npm ci` always could."""
    try:
        lexer = shlex.shlex(cmd.replace("\n", " ; ").replace("`", " ; "), posix=True, punctuation_chars=True)
        lexer.whitespace_split, lexer.commenters = True, ""
        tokens = list(lexer)
    except ValueError:
        return "its quoting does not parse"
    here = os.path.join(root, cwd)
    segments: list[tuple[str, list[str]]] = []
    words: list[str] = []
    before = ""
    redirect = False
    for tok in tokens:
        if tok and set(tok) <= set("();<>|&"):
            if ">" in tok or "<" in tok:
                redirect = ">" in tok
                if words and words[-1].isdigit():
                    words.pop()                       # the 2 of `2>`
                continue
            segments.append((before, words))
            before, words = tok, []
            continue
        if redirect:
            redirect = False
            if not (tok.isdigit() or tok == "-") and not _may_write(tok, here, root):
                return f"it writes to {tok}, outside the copy"
            continue
        words.append(tok)
    segments.append((before, words))
    for joined, seg in segments:
        while seg and (seg[0] in _PREFIXES or seg[0] == "$" or re.match(r"^\w+=", seg[0])):
            seg = seg[1:]
        for inner in (m for w in seg for m in re.findall(r"\$\(([^)]*)\)", w)):
            if why := refused(inner, root, cwd):
                return why
        if not seg:
            continue
        program, args = os.path.basename(seg[0]), seg[1:]
        if program in _SYSTEM:
            return f"`{program}` changes the person's machine, not this copy"
        if program in _MANAGERS and args and args[0] in _ADDS and (program, args[0]) not in (("nvm", "use"), ("fnm", "use")):
            return f"`{program} {args[0]}` changes the versions installed for the person; use one that is there"
        if _global_install(program, args):
            return "it installs for the whole machine, not this copy"
        if program in _SHELLS:
            if joined == "|":
                return "it runs a script from the network"
            if "-c" in args and args.index("-c") + 1 < len(args):
                if why := refused(args[args.index("-c") + 1], root, cwd):
                    return why
        if program == "cd" and args:
            there = os.path.normpath(os.path.join(here, os.path.expanduser(args[-1])))
            if not args[-1].startswith("$(") and not any(_inside(there, r) for r in (root, tools_dir())):
                return f"it leaves the copy for {args[-1]}"
            here = there
        if program in _WRITERS:
            paths = [a for a in args if not a.startswith("-")]
            for p in paths[-1:] if program in _LAST_ARG else paths:
                if not _may_write(p, here, root):
                    return f"it writes to {p}, outside the copy"
    return ""


def _committed(root: str, file: str) -> str | None:
    """`file` as the repository has it — never as the run left it, or a run could quote itself."""
    if not file or os.path.isabs(file) or ".." in file.split("/"):
        return None
    got = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", root, "show", f"HEAD:{file.removeprefix('./')}"],
                         capture_output=True, text=True, errors="replace")
    return got.stdout if got.returncode == 0 else None


def _flat(text: str) -> str:
    return " ".join((text or "").split())


def problems(recipe: Recipe, root: str, person_roots: list[str] | tuple = ()) -> list[str]:
    """What is wrong with a recipe before anything of it runs."""
    out = []
    for s in (*recipe.versions, *recipe.missing):
        text = _committed(root, s.file)
        if len(s.what) > 40:
            out.append(f"\"{s.what[:40]}…\": give only the name and version, like `Python 3.11`")
        if text is None:
            out.append(f"{s.what}: the repository has no file `{s.file}`")
        elif not _flat(s.quote) or _flat(s.quote) not in _flat(text):
            out.append(f"{s.what}: `{s.file}` does not say \"{s.quote}\"")
    for step in (*recipe.install, *recipe.build):
        if not _inside(os.path.join(root, step.cwd), root):
            out.append(f"`{step.cmd}` runs in {step.cwd}, outside the copy")
        elif why := refused(step.cmd, root, step.cwd):
            out.append(f"`{step.cmd}` is not allowed: {why}")
    for p in recipe.path:
        full = os.path.normpath(os.path.join(root, os.path.expanduser(p)))
        if _inside(full, root) or _inside(full, tools_dir()):
            continue
        if not os.path.isabs(os.path.expanduser(p)) or not os.path.isdir(full):
            out.append(f"path `{p}` is not a folder in the copy or an installed one")
        elif os.path.basename(full) not in ("bin", "sbin", "shims"):
            out.append(f"path `{p}` is not a folder of installed programs")
        elif any(r and _inside(full, r) for r in person_roots):
            out.append(f"path `{p}` is in the person's own checkout")
    return out


# ---- a copy that has it ---------------------------------------------------------------------------

#: The files that decide what an install brings; `desk_setup` proves a recipe again when one changes.
MANIFESTS = {"package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "composer.json", "composer.lock",
             "pyproject.toml", "setup.py", "setup.cfg", "uv.lock", "poetry.lock", "pipfile", "pipfile.lock", "gemfile",
             "gemfile.lock", "cargo.toml", "cargo.lock", "go.mod", "go.sum", ".nvmrc", ".node-version",
             ".python-version", ".ruby-version", ".php-version", ".tool-versions", "mise.toml", "runtime.txt"}
_JUNK = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache", ".DS_Store"}


def is_manifest(rel: str) -> bool:
    name = os.path.basename(rel).lower()
    return name in MANIFESTS or (name.startswith("requirements") and name.endswith(".txt"))


def digest(root: str, files) -> str:
    h = hashlib.sha256()
    for rel in sorted(set(files)):
        h.update(rel.encode() + b"\0")
        try:
            with open(os.path.join(root, rel), "rb") as f:
                h.update(f.read())
        except OSError:
            h.update(b"-")
    return h.hexdigest()


def _git_list(root: str, *args: str) -> list[str]:
    got = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", root, "ls-files", "-z", *args],
                         capture_output=True, text=True, errors="replace")
    return [p for p in got.stdout.split("\0") if p]


def tracked(root: str) -> list[str]:
    return _git_list(root)


def _key(root: str, recipe: Recipe) -> str:
    files = [f for f in _git_list(root, "--cached", "--others", "--exclude-standard") if is_manifest(f)]
    return hashlib.sha256((recipe.model_dump_json() + digest(root, files)).encode()).hexdigest()


def _note_file(root: str) -> str:
    return root.rstrip("/") + ".setup.json"           # beside the copy: git never cleans it away


def _note(root: str) -> dict:
    try:
        with open(_note_file(root), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def made_by_install(root: str) -> list[str]:
    """What the install left in the copy and git does not have, folders with a trailing slash."""
    return list(_note(root).get("made") or [])


def installed(root: str, recipe: Recipe) -> bool:
    note = _note(root)
    return note.get("key") == _key(root, recipe) and all(
        os.path.exists(os.path.join(root, m)) for m in note.get("made") or [])


def _env(recipe: Recipe, root: str, where: str) -> dict[str, str]:
    first = []
    for p in recipe.path:
        p = os.path.expanduser(p)
        full = p if os.path.isabs(p) else os.path.join(root, p)
        if where != root and _inside(full, root):
            full = os.path.join(where, os.path.relpath(os.path.realpath(full) if os.path.isabs(p) else full, root))
        first.append(os.path.normpath(full))
    return {**tools_env(), "PATH": os.pathsep.join([*first, os.environ.get("PATH", "")])}


def env_at(root: str, where: str = "") -> dict[str, str]:
    """What commands in this copy run with: the recipe's programs first. `where` is a scratch tree of it."""
    recipe = _note(root).get("recipe") if root else None
    return _env(Recipe(**recipe), root, where or root) if recipe else {}


def failure_line(output: str) -> str:
    """The line that says what went wrong — not the pointer to a log file most installers end on."""
    lines = [ln.strip() for ln in (output or "").splitlines() if ln.strip()]
    hits = [ln for ln in lines if _ERROR_LINE.match(ln) and not _NOISE.search(ln)]
    if hits:
        return hits[0]
    return next((ln for ln in reversed(lines) if not _NOISE.search(ln)), "")


_NOISE = re.compile(r"complete log of this run|_logs/|^npm (?:error|ERR!)\s*$|^npm (?:error|ERR!) code\b",
                    re.IGNORECASE)
_ERROR_LINE = re.compile(r"^(?:npm (?:error|ERR!)|error\b|\[[\w\\]*Exception\]|fatal\b|Your requirements)",
                         re.IGNORECASE)


async def _steps(steps: list[Step], where: str, env: dict[str, str], run) -> tuple[int, str]:
    if run is None:
        from glyph.tools.captured import run_shell_captured as run
    for step in steps:
        try:
            async with asyncio.timeout(STEP_TIMEOUT_S):
                code, output = await run(step.cmd, cwd=os.path.normpath(os.path.join(where, step.cwd)), env=env)
        except TimeoutError:
            code, output = 124, f"did not finish in {STEP_TIMEOUT_S}s"
        except OSError as e:                          # its folder does not exist
            code, output = 127, str(e)
        if code != 0:
            return code, f"$ {step.cmd}\n{output}"
    return 0, ""


def _forget(root: str) -> None:
    for m in made_by_install(root):
        full = os.path.join(root, m.rstrip("/"))
        if os.path.isdir(full) and not os.path.islink(full):
            shutil.rmtree(full, ignore_errors=True)
        elif os.path.lexists(full):
            os.unlink(full)
    if os.path.exists(_note_file(root)):
        os.unlink(_note_file(root))


async def install(root: str, recipe: Recipe, run=None) -> str:
    """Set the copy up; "" when it is, else what failed. What an earlier recipe made goes first."""
    _forget(root)
    before = set(_untracked(root))
    code, output = await _steps(recipe.install, root, {**_env(recipe, root, root), "PIP_REQUIRE_VIRTUALENV": "1"}, run)
    made = [m for m in _untracked(root) if m not in before]
    note = {"key": _key(root, recipe), "recipe": recipe.model_dump(), "made": made}
    if code != 0:
        with open(_note_file(root), "w", encoding="utf-8") as f:
            json.dump(note, f)                        # so `_forget` knows what to take away
        _forget(root)
        first = output.splitlines()[0]
        return f"{first}\n{failure_line(output[len(first):])[:300]}\n\n{output[-3000:]}"
    with open(_note_file(root), "w", encoding="utf-8") as f:
        json.dump(note, f)
    return ""


def _untracked(root: str) -> list[str]:
    """Everything git does not have, ignored or not — the caches of a test run aside."""
    return [p for p in _git_list(root, "--others", "--directory", "--no-empty-directory")
            if not _JUNK & set(p.rstrip("/").split("/")) and not p.endswith(".pyc")]


async def build(where: str, root: str, run=None) -> tuple[int, str]:
    """The recipe's build steps in this tree: what they make belongs to one version of the code."""
    recipe = _note(root).get("recipe")
    if not recipe:
        return 0, ""
    return await _steps(Recipe(**recipe).build, where, env_at(root, where), run)


# ---- the proof ------------------------------------------------------------------------------------

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def counts(output: str) -> tuple[int, int]:
    """(passed, failed) from the runner's own summary; a test that could not run counts as failed."""
    lines = [ln.strip() for ln in _ANSI.sub("", output or "").splitlines()]
    tap = {m.group(1): int(m.group(2)) for ln in lines if (m := re.match(r"^(?:#|ℹ)\s+(pass|fail)\s+(\d+)$", ln))}
    for ln in reversed(lines):
        if m := re.match(r"^Tests: (\d+), Assertions: ", ln):
            bad = sum(int(n) for n in re.findall(r"(?:Errors|Failures): (\d+)", ln))
            return int(m.group(1)) - bad, bad
        if m := re.match(r"^OK \((\d+) tests?", ln):
            return int(m.group(1)), 0
        if re.match(r"^Tests:?\s", ln) or re.search(r"\b\d+ (?:passed|failed|errors?)\b.* in [\d.]+s", ln):
            n = {k: int(v) for v, k in re.findall(r"(\d+) (passed|failed|error)", ln)}
            if n:
                return n.get("passed", 0), n.get("failed", 0) + n.get("error", 0)
    return tap.get("pass", 0), tap.get("fail", 0)


async def prove(root: str, recipe: Recipe, run=None) -> SetupProof:
    """Install the recipe here and run the repository's tests the way the gate before a merge runs them.

    It works when a suite gets through its tests. Tests may fail: the branch may have failures of its own,
    and the gate compares with them. Which of them are the setup's is asked of the run (desk_setup)."""
    from glyph.github import desk_suite
    from glyph.github.desk_proof import _all_checks, _drop_scratch, _scratch
    if run is None:
        from glyph.tools.captured import run_shell_captured as run
    if why := await install(root, recipe, run):
        return SetupProof(False, why=why)
    checks = [c for c in _all_checks(root, include_build=True) if desk_suite._base_name(c) in desk_suite._TEST_CHECKS]
    if not checks:
        where = await _scratch(root, "HEAD")
        try:
            code, output = await build(where, root, run)
        finally:
            await _drop_scratch(root, where)
        return SetupProof(code == 0, why=output[-3000:], no_tests=True)
    got = SetupProof(False)
    silent = []
    for check in checks:
        ran = await desk_suite._run(root, "HEAD", check, overlay={}, run=run)
        if ran is None:
            continue
        if not desk_suite._comparable(check, ran):
            silent.append(f"`{check['name']}` gave no result: {ran.tail}")
            continue
        passed, failed = counts(ran.output)
        if ran.passed and not passed:
            got.uncounted.append(check["name"])
        got.ok = True
        got.passed += passed
        got.failed += failed
        got.failing += sorted(desk_suite.failing_tests(ran.output))
    got.why = "\n\n".join(silent)
    return got
