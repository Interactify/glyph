"""Did the fix hand-edit a dependency?

A fix session could not get the test suite to run, worked out that Laravel 8 needs
`#[\\ReturnTypeWillChange]` on its `ArrayAccess` methods under a newer PHP, and edited the framework
inside `vendor/` to add it. Its replacement wrote a literal `\\n` instead of a newline and left 19
framework files unparseable, so the application could no longer boot at all. The gate saw a clean,
scoped, two-file diff — because `/vendor` is in `.gitignore` and `git diff` has nothing to say about
it. The fix was delivered and merged.

Two things make this worth its own guard rather than a note in a directive:

  * It is invisible to every check we have. Not the diff, not the scope rule, not a code review — the
    change simply is not in the repository.
  * It cannot reach production even when it is correct. The next `composer install` on any other
    machine discards it, so the fix works here and nowhere else. That is the same defect as rewriting
    an applied migration, arriving through a different door, and it is why this REJECTS rather than
    warns.

The exemption is the manifest. A fix that upgrades a package legitimately rewrites half of
`node_modules`, and it says so by changing `package.json` or the lock file in the tracked diff. A fix
that rewrites vendored code while the manifest sits still has hand-patched somebody else's source."""
from __future__ import annotations

import os

#: dependency directory → the tracked files whose change licenses rewriting it.
DEP_DIRS: dict[str, tuple[str, ...]] = {
    "vendor": ("composer.json", "composer.lock"),
    "node_modules": ("package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
                     "bun.lock", "bun.lockb"),
    "Pods": ("Podfile", "Podfile.lock"),
    ".venv": ("pyproject.toml", "poetry.lock", "uv.lock", "requirements.txt"),
    "venv": ("pyproject.toml", "poetry.lock", "uv.lock", "requirements.txt"),
}

#: Paths inside a dependency directory that churn on their own — build caches, regenerated
#: autoloaders, re-linked binaries. The gate itself runs the project's build, and a build that warms
#: `node_modules/.cache` must not read as someone patching a dependency.
_VOLATILE = ("/.cache/", "/.vite/", "/.turbo/", "/.bin/", "/.package-lock.json", "/.yarn-integrity",
             "/vendor/composer/", "/.DS_Store", "/.pytest_cache/", "/__pycache__/")

#: The bookkeeping a package manager rewrites when it actually installs something. A run that
#: touched one of these performed a real install — which is allowed to rewrite the directory even
#: when no manifest changed, because restoring a broken or missing `vendor/` is legitimate work. A
#: hand edit never touches them. (Composer helps here too: it preserves the archive's timestamps on
#: extraction, so a properly installed file reads as years old while a patched one reads as now.)
_INSTALL_MARKERS = ("vendor/composer/installed.json", "node_modules/.package-lock.json",
                    "node_modules/.yarn-integrity", "node_modules/.modules.yaml",
                    "Pods/Manifest.lock")

#: Bound the walk. node_modules routinely holds a hundred thousand files, and this runs on every fix.
_MAX_ENTRIES = 400_000


def _is_volatile(rel: str) -> bool:
    return any(frag in "/" + rel for frag in _VOLATILE)


def touched_since(working_dir: str, started: float, *, cap: int = 20) -> list[str]:
    """Files inside a dependency directory modified after `started`, as repo-relative paths.

    Walks with a budget and stops at `cap` hits: the answer is "something was patched, here is an
    example", not an inventory."""
    out: list[str] = []
    if not working_dir or not started:
        return out
    seen = 0
    for dep in DEP_DIRS:
        root = os.path.join(working_dir, dep)
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            for name in filenames:
                seen += 1
                if seen > _MAX_ENTRIES:
                    return out
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, working_dir)
                if _is_volatile(rel):
                    continue
                try:
                    if os.stat(full).st_mtime > started:
                        out.append(rel)
                        if len(out) >= cap:
                            return out
                except OSError:
                    continue
    return out


def manifest_changed(changed: list[str]) -> bool:
    """Did the tracked diff touch any dependency manifest or lock file? That is a fix declaring, in
    the repository, that it changed what is installed."""
    names = {os.path.basename(c) for c in (changed or [])}
    return any(names & set(manifests) for manifests in DEP_DIRS.values())


def install_ran(working_dir: str, started: float) -> bool:
    """Did a package manager actually install during this run? Measured from its own bookkeeping,
    which `composer install` and `npm install` rewrite and a text substitution never does."""
    for marker in _INSTALL_MARKERS:
        try:
            if os.stat(os.path.join(working_dir, marker)).st_mtime > started:
                return True
        except OSError:
            continue
    return False


def hand_edited(working_dir: str, started: float, changed: list[str], *, cap: int = 20) -> list[str]:
    """Vendored files this run rewrote on its own authority. Empty when the manifest changed (an
    upgrade, declared in the tracked diff) or when a package manager ran (an install, declared in the
    directory's own bookkeeping) — both are allowed to rewrite whatever they like."""
    if manifest_changed(changed) or install_ran(working_dir, started):
        return []
    return touched_since(working_dir, started, cap=cap)


def guard_message(paths: list[str]) -> str:
    listed = "\n".join(f"  - {p}" for p in paths[:10])
    more = f"\n  … and more" if len(paths) > 10 else ""
    return (
        "This run modified vendored dependency code without changing any manifest or lock file:\n"
        f"{listed}{more}\n\n"
        "Those files are not in the repository — `.gitignore` excludes them — so the change is in no "
        "diff, no review, and no deploy. The next `composer install` / `npm install` on any other "
        "machine discards it. It works here and nowhere else, which is why this is rejected even "
        "though the diff looked clean.\n\n"
        "Undo it and restore the dependency to its published state (`composer reinstall <pkg>`, or "
        "delete the directory and install again).\n\n"
        "If the dependency genuinely needs to change, do it through the manifest: upgrade or pin the "
        "package, or add a patch file that the install step applies, so the change is recorded and "
        "travels. If you were patching a dependency to get the test suite to run, that is a broken "
        "environment, not a task — say so plainly and stop. Reporting that the suite cannot run is a "
        "useful answer; silently patching someone else's source until it does is not."
    )
