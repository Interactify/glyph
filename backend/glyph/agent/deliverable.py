"""The deliverable census — did the finished plan actually produce the thing?

`is_complete(tree)` says every task reached status done. This module answers the question that
status cannot: does what the tasks PROMISED exist on disk, and is it more than prose? A project
session once wrote one markdown file, passed every gate, and reported the whole project done —
each layer below only ever judged its own step. This is the layer that judges the sum.

Pure and injected (house style): no engine imports, filesystem access only through the paths it is
handed, deterministic throughout. The engine runs it before declaring a plan-session done; a
failing census turns "done" into "blocked" with an explanation — never a quiet green tick."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


#: Kept in sync with loop.DOC_EXTS by the caller passing it in — the census never hardcodes what
#: counts as prose so the two can't drift.
_DEFAULT_DOC_EXTS = {".md", ".markdown", ".rst", ".txt"}

_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build",
              ".next", "target", ".glyph"}


@dataclass(frozen=True)
class Census:
    ok: bool
    reason: str
    produced: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"ok": self.ok, "reason": self.reason,
                "produced": list(self.produced), "missing": list(self.missing)}


def workspace_has_code(work_dir: str, *, doc_exts: set[str] | None = None) -> bool:
    """Existence test: is there ANY non-doc source file in the workspace? Bounded walk, stops at
    the first hit."""
    doc_exts = doc_exts or _DEFAULT_DOC_EXTS
    base = Path(work_dir)
    if not base.is_dir():
        return False
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.startswith(".")]
        for f in files:
            if f.startswith("."):
                continue
            ext = os.path.splitext(f)[1].lower()
            if ext and ext not in doc_exts and ext not in (".json", ".lock", ".log"):
                return True
    return False


#: A walk that stops here has seen enough of a workspace to answer "is it anywhere below".
_MAX_WALK = 50_000


def _workspace_files(base: Path) -> set[str]:
    """Every file under the workspace, as a posix path relative to it — skipping what is never a
    deliverable (dependencies, build output, VCS, Glyph's own folder)."""
    out: set[str] = set()
    for root, dirs, names in os.walk(base):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        rel = Path(root).relative_to(base).as_posix()
        for name in names:
            out.add(name if rel == "." else f"{rel}/{name}")
            if len(out) >= _MAX_WALK:
                return out
    return out


def _found_below(promised: str, files: set[str]) -> bool:
    """A promised path is there when it exists below the workspace root, not only AT it.

    Acceptance is written about the app, and the app is not always the workspace: the Global Front
    plan worked in `llmtest/cc` while the game lived in `cc/global-front/`, so "core/rng.js" meant
    `global-front/src/core/rng.js`. The census looked only at the root, found none of the six files
    every task had built and verified, and turned a finished plan into "blocked — the plan finished
    without its deliverable". Matched on whole path segments, so `core/rng.js` does not match
    `mycore/rng.js`."""
    want = promised.strip().replace("\\", "/").removeprefix("./")
    return any(f == want or f.endswith("/" + want) for f in files)


def _found_elsewhere(promised: str, roots, work_dir: str, walked: dict[str, set[str]]) -> bool:
    """Is the promised path in one of `roots` — at it, or below it as `_found_below` reads it? A root
    that is the workspace or holds it is skipped: the workspace was asked already, and walking the
    folder around it would find the path in any repository at all."""
    ws = os.path.realpath(work_dir) if work_dir else ""
    for root in roots or []:
        if not root:
            continue
        real = os.path.realpath(root)
        if ws and (ws == real or ws.startswith(real.rstrip(os.sep) + os.sep)):
            continue
        r = Path(root)
        try:
            if (r / promised).exists():
                return True
            if not r.is_dir():
                continue
        except (OSError, ValueError):
            continue
        if root not in walked:
            walked[root] = _workspace_files(r)
        if _found_below(promised, walked[root]):
            return True
    return False


def _is_bookkeeping(path: str) -> bool:
    """Glyph's own record of the work, which is never the work itself. `.glyph/` only: a leftover
    `docs/atlas/` counted here too while Glyph generated it, so a plan that delivered a document
    there read as finished with no deliverable at all. The atlas is deleted and that path is now
    the person's ordinary docs directory, which a plan may legitimately deliver into."""
    return path.startswith(".glyph/")


def deliverable_census(nodes: list, work_dir: str, *,
                       baseline_owned: bool,
                       extract_path_check,
                       changed_since_start: list[str] | None = None,
                       doc_exts: set[str] | None = None,
                       elsewhere=None) -> Census:
    """Judge a finished plan's output as a whole.

    `nodes`: the tree's TaskNode-shaped nodes (duck-typed: acceptance, result_files, touched, status).
    `baseline_owned`: whether Glyph owns the workspace's git baseline — a project it is building, where
    a plan that changed nothing is a failure. In a repository someone else owns, a plan may rightly
    change nothing (the bug was already fixed, the question was answered), so it is not judged there.
    `changed_since_start`: every path the project's repositories changed since the plan's first task
    started (`dev_env.changed_since`) — None when that could not be read, which is not "nothing".
    `extract_path_check`: accept_runner.extract_path_check, injected to avoid an agent-layer import
    cycle and so tests control it.
    `elsewhere(node) -> [root]`: the other repositories of the project a task's promised path may be
    in, in order — the ones that task changed, then every part. A project can be several
    repositories side by side; a promise is written about the work, and the work of a task may be in
    a sibling of the session's folder. None (one repository) looks in the workspace alone, as always.

    What a plan produced is read from evidence every repository has: what each task recorded it
    touched, and the history since the plan started. Not from `result_files` alone — those come from
    the commit Glyph makes after a task, and were empty for a milestone of ten tasks whose sub-agents
    committed their own code (session 8a388912), as they are in every repository Glyph does not own.

    Rules, in order:
      1. A path an acceptance criterion PROMISED that does not exist on disk → fail.
      2. Everything produced is prose AND the workspace holds no code (greenfield that built only
         documents) → fail. A docs-only diff into an existing codebase passes — that is a
         legitimate docs task.
      3. Nothing produced at all → fail when the baseline was owned and the history was read and
         shows nothing either; otherwise "could not audit" passes with the reason on record rather
         than an invented failure.
    """
    doc_exts = doc_exts or _DEFAULT_DOC_EXTS
    base = Path(work_dir) if work_dir else None

    produced: list[str] = []
    seen: set[str] = set()
    evidence = [f for n in (nodes or [])
                for f in [*(getattr(n, "result_files", None) or []), *(getattr(n, "touched", None) or [])]]
    for f in [*evidence, *(changed_since_start or [])]:
        # Glyph's own task tree rode along in older task commits; it is not what a plan produced
        if f and f not in seen and not f.startswith(".glyph/"):
            seen.add(f)
            produced.append(f)

    # 1) promised paths
    missing: list[str] = []
    if base is not None and base.is_dir():
        files: set[str] | None = None          # walked once, only if a promise is not at the root
        walked: dict[str, set[str]] = {}       # the other repositories, each walked once if asked
        for n in (nodes or []):
            if getattr(n, "status", "") != "done":
                continue
            check = extract_path_check(getattr(n, "acceptance", "") or "")
            if check and check.get("type") == "file_exists":
                path = check.get("path", "")
                if not path or (base / path).exists():
                    continue
                if files is None:
                    files = _workspace_files(base)
                if _found_below(path, files):
                    continue
                if elsewhere is not None and _found_elsewhere(path, elsewhere(n), work_dir, walked):
                    continue
                missing.append(path)
    if missing:
        return Census(ok=False,
                      reason="The plan finished, but files its own acceptance criteria promised "
                             "do not exist in the workspace.",
                      produced=produced, missing=missing)

    # 2) docs-only greenfield
    interesting = [p for p in produced if not _is_bookkeeping(p)]
    if interesting and base is not None:
        all_docs = all(os.path.splitext(p)[1].lower() in doc_exts for p in interesting)
        if all_docs and not workspace_has_code(work_dir, doc_exts=doc_exts):
            return Census(ok=False,
                          reason="Every file this plan produced is a document, and the workspace "
                                 "contains no code — the project was described, not built.",
                          produced=produced)

    # 3) nothing at all
    if not interesting:
        if changed_since_start is None:
            return Census(ok=True,
                          reason="could not audit: no task recorded what it changed, and the history "
                                 "since the plan started could not be read", produced=produced)
        if baseline_owned:
            return Census(ok=False,
                          reason="The plan finished but no files were produced at all — nothing in "
                                 "any of the project's repositories changed since it started.",
                          produced=produced)
        return Census(ok=True,
                      reason="not judged: nothing changed since the plan started, in a repository "
                             "Glyph does not own", produced=produced)

    return Census(ok=True, reason="deliverables present", produced=produced)
