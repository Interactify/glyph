"""Read-only discovery of Git repositories below a project's configured root."""

from __future__ import annotations

import configparser
import os
import re
import stat
from collections import deque

from glyph import config

# Discovery is deliberately conservative: this is a UI aid, not a filesystem-wide index.
MAX_DEPTH = 4
MAX_DIRECTORIES = 2_000
MAX_REPOSITORIES = 100
MAX_ERRORS = 100

SKIP_DIRECTORIES = {
    ".git", ".hg", ".svn", ".bzr",
    "node_modules", "bower_components", "vendor", "venv", ".venv",
    "__pycache__", "site-packages", "build", "dist", "target", "out",
    ".tox", ".nox", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".jj", ".next", ".nuxt", ".turbo", "coverage",
    "third_party", "third-party", "submodules", "external", "Pods",
}

_REMOTE_RE = re.compile(
    r"^(?:https?://[^/]+/|ssh://(?:[^@]+@)?[^/]+/|git://[^/]+/|[^@:\s]+@[^:\s]+:)"
    r"([^/\s]+)/([^/\s]+?)(?:\.git)?/?$"
)


def _failure(root_dir: str, message: str) -> dict:
    return {
        "ok": False,
        "root_dir": root_dir,
        "repositories": [],
        "errors": [],
        "error": message,
    }


def _path_key(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _is_git_checkout(path: str) -> tuple[bool, str]:
    """Recognize both normal repositories and linked worktrees without following `.git` links."""
    git_path = os.path.join(path, ".git")
    try:
        mode = os.lstat(git_path).st_mode
    except FileNotFoundError:
        return False, ""
    except OSError as exc:
        return False, f"{git_path}: {exc}"
    return stat.S_ISDIR(mode) or stat.S_ISREG(mode), ""


def _read_origin_url(repo_path: str) -> str:
    """Read `remote.origin.url` directly from `.git/config` without spawning git or touching the network."""
    git_path = os.path.join(repo_path, ".git")
    gitdir = git_path
    try:
        st = os.lstat(git_path)
    except OSError:
        return ""
    if stat.S_ISREG(st.st_mode):
        try:
            with open(git_path, encoding="utf-8", errors="replace") as fh:
                first = fh.readline().strip()
        except OSError:
            return ""
        if not first.lower().startswith("gitdir:"):
            return ""
        raw_dir = first.split(":", 1)[1].strip()
        gitdir = raw_dir if os.path.isabs(raw_dir) else os.path.normpath(os.path.join(repo_path, raw_dir))
    elif not stat.S_ISDIR(st.st_mode):
        return ""

    candidates = [os.path.join(gitdir, "config")]
    commondir_file = os.path.join(gitdir, "commondir")
    if os.path.isfile(commondir_file):
        try:
            common = open(commondir_file, encoding="utf-8", errors="replace").read().strip()
            if common:
                common_path = common if os.path.isabs(common) else os.path.normpath(os.path.join(gitdir, common))
                candidates.append(os.path.join(common_path, "config"))
        except OSError:
            pass

    for cfg_path in candidates:
        if not os.path.isfile(cfg_path):
            continue
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read(cfg_path, encoding="utf-8")
        except (OSError, configparser.Error):
            continue
        if parser.has_section('remote "origin"') and parser.has_option('remote "origin"', "url"):
            return parser.get('remote "origin"', "url").strip()
    return ""


def _parse_remote(url: str) -> tuple[str, str]:
    """Return `(owner, 'owner/repo')` from a git remote URL, or `('', '')`."""
    m = _REMOTE_RE.match((url or "").strip())
    if not m:
        return "", ""
    owner, repo = m.group(1), m.group(2)
    return owner, f"{owner}/{repo}"


def _suggest_name(folder_name: str, used: set[str]) -> str:
    base = folder_name.strip() or "root"
    name = base
    suffix = 2
    while name.lower() in used:
        name = f"{base}-{suffix}"
        suffix += 1
    used.add(name.lower())
    return name


def scan_repositories(raw_root: str, parts: list[dict], *, known_owners: set[str] | list[str] | None = None) -> dict:
    """Return repository suggestions without writing to the checkout or changing project state."""
    if not raw_root or not raw_root.strip():
        return _failure("", "project has no root directory")

    root = os.path.realpath(config.resolve_working_dir(raw_root))
    if not os.path.isdir(root):
        return _failure(root, f"project root directory does not exist: {root}")

    repositories: list[dict] = []
    errors: list[dict] = []
    error_truncated = False
    directory_limit_reached = False

    def report_error(path: str, message: str) -> None:
        nonlocal error_truncated
        if len(errors) < MAX_ERRORS:
            errors.append({"path": path, "message": message})
        elif not error_truncated:
            error_truncated = True
            errors.append({
                "path": path,
                "message": f"error limit ({MAX_ERRORS}) reached; additional errors omitted",
            })

    existing_paths = {
        _path_key(part["root_dir"]) for part in parts if part.get("root_dir")
    }
    owners = {o.strip().lower() for o in (known_owners or ()) if o and o.strip()}
    for part in parts:
        slug = str(part.get("repo_slug") or "").strip()
        if "__" in slug:
            owners.add(slug.split("__", 1)[0].lower())
        elif "/" in slug:
            owners.add(slug.split("/", 1)[0].lower())
    used_names: set[str] = set()
    discovered_repo_paths: set[str] = set()
    queue = deque([(root, 0)])
    visited = 0

    while queue:
        if visited >= MAX_DIRECTORIES:
            if not directory_limit_reached:
                report_error(root, f"directory limit ({MAX_DIRECTORIES}) reached; scan incomplete")
            break
        current, depth = queue.popleft()
        visited += 1

        is_repo, git_error = _is_git_checkout(current)
        if git_error:
            report_error(current, git_error)
        if is_repo:
            if len(repositories) >= MAX_REPOSITORIES:
                report_error(current, f"repository limit ({MAX_REPOSITORIES}) reached; scan incomplete")
                break

            relative_path = "." if current == root else os.path.relpath(current, root).replace(os.sep, "/")
            name = _suggest_name(os.path.basename(current), used_names)
            key = _path_key(current)
            parent = os.path.dirname(current)
            nested = False
            while parent != current:
                if _path_key(parent) in discovered_repo_paths:
                    nested = True
                    break
                current_parent = parent
                parent = os.path.dirname(parent)
                if parent == current_parent:
                    break

            path_key = key
            already_part = path_key in existing_paths
            lower_name = name.lower()
            name_conflict = any(
                bool(part.get("root_dir"))
                and _path_key(part["root_dir"]) != path_key
                and str(part.get("name") or "").strip().lower() == lower_name
                for part in parts
            )
            remote_owner, remote_slug = _parse_remote(_read_origin_url(current))
            if relative_path == "." and remote_owner:
                owners.add(remote_owner.lower())
            if not remote_owner:
                ownership = "local"
            elif owners and remote_owner.lower() in owners:
                ownership = "owned"
            elif owners:
                ownership = "external"
            else:
                ownership = "unknown"
            recommended = not already_part and not name_conflict and not nested and ownership != "external"
            repositories.append({
                "path": current,
                "relative_path": relative_path,
                "name": name,
                "already_part": already_part,
                "name_conflict": name_conflict,
                "nested": nested,
                "remote_owner": remote_owner,
                "remote_slug": remote_slug,
                "ownership": ownership,
                "recommended": recommended,
            })
            discovered_repo_paths.add(key)

        if depth >= MAX_DEPTH:
            continue
        try:
            with os.scandir(current) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name)
        except OSError as exc:
            report_error(current, str(exc))
            continue

        for entry in entries:
            try:
                # Skipping every symlinked directory is stricter than merely checking its target:
                # a link can never redirect discovery outside the configured root.
                if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                    continue
                # Hidden folders (.claude/worktrees, .glyph, .cache, …) are local tooling/state, not parts.
                if entry.name.startswith(".") or entry.name in SKIP_DIRECTORIES:
                    continue
                if len(queue) >= MAX_DIRECTORIES:
                    directory_limit_reached = True
                    report_error(root, f"directory limit ({MAX_DIRECTORIES}) reached; scan incomplete")
                    break
                queue.append((entry.path, depth + 1))
            except OSError as exc:
                report_error(entry.path, str(exc))
        if directory_limit_reached:
            break

    return {
        "ok": True,
        "root_dir": root,
        "repositories": repositories,
        "errors": errors,
    }
