"""Verification here is LOCAL, and a fix must not quietly move it to GitHub.

Glyph's gate runs the project's suite, its build and its boot smoke against the exact commit it is
judging, on this machine, before anything is delivered or merged. `GithubRepoManager.merge_pr`
already refuses `--auto` for precisely this reason — that flag "hands the decision to GitHub Actions
and merges later, out of" the gate's sight. The principle was written down in code; nothing enforced
it. On the managed Acme project, commit c3543ae ("Replace 30 version-assert audit tests with a
real audit gate") added `.github/workflows/ci.yml`, and every check we have said yes: the file is in
the diff, the suite stayed green, the change looked like tidy engineering.

That is the shape of the failure. A new workflow cannot be caught by RUNNING anything — locally it is
inert text, so the suite is as green with it as without. It has to be judged on the SHAPE of the
change, which is what this module does: from `git diff --name-status` for what the fix committed,
and from `git ls-files --others` for what it merely wrote. Both are needed, because a workflow
reaches the fix branch by either route — see `untracked_workflows` for the measurement.

The asymmetry is the opposite of the migration guard's. There, `A` is the correct fix and `M` is the
violation; here `A` is the violation — introducing CI where there was none — and `M` is ordinary
work. A repository that already has GitHub Actions is not the case this rule exists for: its CI
predates the fix, deleting or editing that file is legitimate (bumping a pinned action, correcting a
deploy job, changing a cron), and blocking every such edit would refuse real work in every repository
on the board that uses Actions for anything at all.

What that costs, stated plainly: this does NOT catch a test-running job appended to a workflow the
repository already has. That is the same defect through a different door, and the diff alone cannot
separate it from a legitimate edit without parsing and judging YAML. It is left to the human who
reads the diff — which is also why the message below is written for a person, not just for a retry.
"""
from __future__ import annotations

from typing import Awaitable, Callable

#: The directory GitHub actually reads, at the repository ROOT and nowhere else. Anchoring here is
#: what keeps the guard off `.github/ISSUE_TEMPLATE/`, `.github/CODEOWNERS`, `.github/actions/`, and
#: any `workflows/` directory elsewhere in the tree — an app with a `src/workflows/` module, a
#: dependency's own `.github/workflows/` vendored under `node_modules/`. What it does NOT cover: a
#: nested `.github/workflows/` in a monorepo package. GitHub never runs those, so they introduce no
#: CI; if such a directory is ever the real repository root, the guard sees it as a root anyway,
#: because these paths come from that repository's own `git diff`.
_CI_ROOT = (".github", "workflows")

#: Only what GitHub will EXECUTE. A README or a `.gitkeep` added beside the workflows starts no
#: pipeline, and rejecting a fix over it would be the guard inventing a violation.
_WORKFLOW_SUFFIXES = (".yml", ".yaml")


def is_workflow(path: str) -> bool:
    """Is `path` a GitHub Actions workflow — a file GitHub would run on push?

    Matched case-insensitively on the two directory segments: a fix that writes `.github/Workflows/`
    on a case-insensitive filesystem (every default macOS checkout) lands in the real directory, and
    there is no legitimate `.github/WORKFLOWS` that is something other than CI."""
    p = (path or "").strip().replace("\\", "/").strip("/")
    if not p:
        return False
    parts = [seg for seg in p.split("/") if seg and seg != "."]
    if len(parts) < 3:                                   # .github/workflows/<file>, at minimum
        return False
    if tuple(seg.lower() for seg in parts[:2]) != _CI_ROOT:
        return False
    return parts[-1].lower().endswith(_WORKFLOW_SUFFIXES)


def added_workflows(name_status: str) -> list[str]:
    """The workflows this diff INTRODUCES, from `git diff --name-status` output.

    `A` is the plain case. `R`/`C` are here because `git mv .github/ci.yml .github/workflows/ci.yml`
    creates a live workflow just as surely as writing one, and only the DESTINATION path tells you
    that — so a rename counts when it lands in the directory from outside it, and not when it merely
    renames one workflow to another (that repository already had CI). `M` and `D` never count.

    Tolerant by design, like the migration guard: anything that isn't a `STATUS<TAB>PATH` row is
    ignored, so `--stat` text or a stray header produces no findings rather than nonsense ones."""
    out: list[str] = []
    for line in (name_status or "").splitlines():
        fields = line.split("\t")
        if len(fields) < 2:
            continue
        status = fields[0].strip()[:1].upper()
        if status == "A":
            dest, src = fields[1].strip(), ""
        elif status in ("R", "C") and len(fields) >= 3:
            dest, src = fields[2].strip(), fields[1].strip()
        else:
            continue
        if is_workflow(dest) and not is_workflow(src) and dest not in out:
            out.append(dest)
    return out


def guard_message(paths: list[str]) -> str:
    """What the fix session — and the person reading the rejection — is told. Written to explain the
    standard rather than announce a refusal, because "add CI" is a genuinely reasonable instinct and
    the reason it is wrong HERE is not obvious from the diff."""
    listed = "\n".join(f"  - {p}" for p in paths)
    return (
        "This change adds GitHub Actions workflows to a repository that had none:\n"
        f"{listed}\n\n"
        "Verification in this project is local, and that is a deliberate standard, not an oversight. "
        "Every fix is judged by running this repository's own test suite, build and boot smoke on "
        "this machine, against the exact commit being delivered, before anything is merged — which "
        "is also why merges here never use `gh pr merge --auto`: that would hand the decision to "
        "GitHub Actions and merge later, out of the gate's sight.\n\n"
        "A workflow file moves that judgement somewhere the gate cannot see. It runs after the "
        "merge, on someone else's machine, on a schedule nothing here controls; when it is red no "
        "one is stopped, and when it is green nothing local has been proven. It also cannot be "
        "checked by the very thing that is checking you: locally the file is inert text, so the "
        "suite is exactly as green with it as without it. That is why this is rejected even though "
        "every other check passed.\n\n"
        "Delete the workflow files and put the same checks where they will actually run: in the "
        "project's own test suite, its build command, or a script the suite invokes. If the point "
        "was to enforce something no test currently covers, write that test — a check that fails on "
        "today's code and passes after the fix is worth more here than a pipeline, because the gate "
        "runs it.\n\n"
        "If the work genuinely cannot be verified without CI, say so plainly and stop. That is a "
        "useful answer, and it is a decision about how this project is verified — which belongs to "
        "a human."
    )


async def untracked_workflows(working_dir: str,
                              run_command: Callable[[list[str], str], Awaitable[str]]) -> list[str]:
    """Workflows sitting in the tree that git is not tracking yet.

    `git diff` cannot see these, against any ref — an untracked file is in no diff at all — and that
    is not a corner case here. A fix session that writes `.github/workflows/ci.yml` and then commits
    its own work the ordinary way (`git add src/ tests/ && git commit`) leaves the workflow unstaged.
    `finalize` sweeps exactly that leftover onto the fix branch with `git add -A`, AFTER this gate
    has already passed the fix, and nothing re-checks afterwards. Measured in a real repository: the
    diff says only `M app.py` and `added_workflows` finds nothing, while re-running the same diff
    after the sweep says `A .github/workflows/ci.yml`. The file reaches the PR judged by nobody.
    `vendor_guard` consults the filesystem rather than the diff for the same class of reason.

    `--exclude-standard` is the substance of this, not a detail: it makes the list exactly what
    `git add -A` would commit. A workflow `.gitignore` excludes is left alone because the sweep will
    not commit it either — it cannot reach the branch, so there is nothing to reject.

    `git status --porcelain` is NOT usable for this, measured: for a fresh `.github/` it prints the
    collapsed directory `?? .github/`, which names no file, and `is_workflow` correctly refuses it.

    What this does NOT cover: it has no time anchor, so a workflow that was ALREADY untracked in the
    tree before the fix started is reported as this fix's doing. Inside the loop that state cannot
    arrive — dispatch refuses to run at all in a tree with any untracked file (`git status
    --porcelain`, the generated atlas aside) — but a caller that skips that guard would be blamed for
    a file it did not write. Nor does it cover a workflow that was already TRACKED before the fix:
    that repository already had CI, which is the case this rule deliberately leaves alone."""
    try:
        out = await run_command(["git", "ls-files", "--others", "--exclude-standard", "--"],
                                working_dir)
    except Exception:
        return []
    found: list[str] = []
    for line in (out or "").splitlines():
        path = line.strip()
        if path and is_workflow(path) and path not in found:
            found.append(path)
    return found


async def added_since(working_dir: str, base_ref: str,
                      run_command: Callable[[list[str], str], Awaitable[str]]) -> list[str]:
    """The workflows this working tree introduces relative to `base_ref`, by either route: committed,
    where the diff shows it, or merely written, where only the filesystem does.

    Best-effort, and the two halves fail independently: a git failure in one yields no findings from
    that half rather than discarding the other, so the guard can never turn a broken checkout into a
    rejected fix — nor lose a real finding to an unrelated error."""
    try:
        out = await run_command(["git", "diff", "--name-status", base_ref, "--"], working_dir)
    except Exception:
        out = ""
    found = added_workflows(out or "")
    for path in await untracked_workflows(working_dir, run_command):
        if path not in found:
            found.append(path)
    return found
