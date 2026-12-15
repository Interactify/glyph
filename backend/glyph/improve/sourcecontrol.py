"""What one repository has waiting, and the three things a person may do about it from inside Glyph.

This is the backend of the source-control bar — the thin strip that appears when a project's tree is
dirty and is not there when it is not. It is deliberately not a panel: uncommitted changes are only
interesting when there are any.

Two things make this different from the same buttons in an editor, and both shape what is here:

  * The changes may not be the person's. In VS Code you made the edit and know what it was; in Glyph
    an agent may have made it while you were out. So `git checkout --` is not offered — discarding
    would throw away work nobody has read. Setting the work ASIDE (`setaside.set_aside`, a marked
    `git stash`) reaches the same place from the person's side, the tree becomes clean, and it is
    recoverable. Which only counts if they are told where it went, so every answer here carries the
    ref and the command that brings it back.
    The Changes tab's Discard is the same thing for chosen files (`discard_files`): offered where the
    change is on screen, and kept aside rather than thrown away.
  * `run_command` returns stdout and drops the exit code (server.py::_run_command). A push that was
    rejected and a push that went through both come back as the empty string. So nothing here is
    concluded from a command having run: the branch's distance from its upstream is measured again
    afterwards, and that measurement is the answer.

The commit lands on whatever branch is checked out — there is no branch picker, and `commit_here`
refuses outright on a detached HEAD. See `commit_here` for why that is the whole of the branch
policy.
"""
from __future__ import annotations

import os

from glyph.improve.setaside import entries as set_aside_entries, give_back, set_aside
from glyph.improve.uncommitted import commit_uncommitted, describe_uncommitted

#: The reason written into the stash subject when a PERSON pressed Set aside, as opposed to the
#: improve loop bracketing a fix with one. This is the sentence they read in `git stash list`; what
#: distinguishes the entry to CODE is `setaside.BY_HAND_TAG`, which `set_aside(by_hand=True)` writes
#: alongside it. The two are not interchangeable: the startup sweep pops every entry it considers
#: abandoned, and it decides on the tag. Prose here once carried the whole distinction, and the sweep
#: — which reads only the marker — undid a person's deliberate Set aside at the next restart.
BY_HAND = "you set it aside yourself"
#: How a Discard from the Changes tab begins its reason, followed by the files it took. The bar reads
#: it back to say "Discarded by you: a.php" rather than "Set aside by you" — what the person did.
DISCARDED = "you discarded"


async def _git(run_command, args: list[str], root: str) -> str:
    """git stdout, stripped, or "" — never raises. The same shape `setaside._out` uses.

    Swallowing matters for what the caller then believes: a repository git cannot read at all
    answers "" to every question here, which reads as a clean tree with nothing ahead — so the bar
    is ABSENT. That is the right way for this to fail. The opposite arrangement (assume dirty, or
    surface a spawn error in a strip of chrome on every screen) puts a scary, unactionable box in
    front of someone who did nothing wrong."""
    try:
        return (await run_command(["git", *args], root)).strip()
    except Exception:
        return ""


async def _count(run_command, root: str, *spec: str) -> int:
    raw = await _git(run_command, ["rev-list", "--count", *spec], root)
    try:
        return int(raw.split()[0])
    except (ValueError, IndexError):
        return 0


#: How many commits the expanded row lists. A branch that has never been pushed can be arbitrarily
#: far from the remote, and this is a strip of chrome above the status bar, not a log viewer.
COMMIT_LIST_CAP = 20


async def _publish_remote(run_command, root: str) -> str:
    """The remote a FIRST push would go to, or "" when there is no unambiguous answer.

    "" is an answer, not a failure — it is what makes the bar offer nothing, and both cases that
    produce it are cases where offering something would be worse:

      * no remote at all. Publishing is impossible, and `HEAD --not --remotes` then spans the entire
        history, so a local-only checkout would report thousands of "unpublished" commits and park
        an unactionable row on every screen.
      * several remotes and none called `origin`. Choosing one for the person is how a branch ends
        up on the wrong server, which for a repository that has both a fork and an upstream is not a
        hypothetical."""
    names = [n.strip() for n in (await _git(run_command, ["remote"], root)).splitlines() if n.strip()]
    if "origin" in names:
        return "origin"
    return names[0] if len(names) == 1 else ""


async def _commits(run_command, root: str, spec: list[str]) -> list[dict]:
    """The commits in `spec`, newest first — what the expanded row shows when files are not what is
    holding it open. A row that could not be opened, or opened onto nothing, is the reason the bar
    read as a label: there was no answer to "what is actually in there?"."""
    raw = await _git(
        run_command,
        ["log", "--format=%h%x09%s", "-n", str(COMMIT_LIST_CAP), *spec], root)
    out = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        sha, _, subject = line.partition("\t")
        out.append({"sha": sha.strip(), "subject": subject.strip()})
    return out


async def publish_branch(root: str, *, run_command) -> dict:
    """Put a branch that has never been pushed onto the remote for the first time, and check it went.

    A different verb from Push, deliberately, and not a friendlier spelling of it: Push sends commits
    up a tracking branch that already exists, this CREATES the branch on the remote and sets it as
    the upstream. `push_repo` refuses without an upstream on purpose — it will not let
    `push.autoSetupRemote` create a remote branch nobody asked for behind a one-word button — and
    that refusal used to be the end of the road. The bar could commit onto a branch and then neither
    show it nor publish it: one lock removed, another installed downstream.

    The oracle is the same as everywhere else in this module, for the same reason. `run_command`
    drops the exit code, so a push refused by a protected ref, a missing credential or a remote that
    does not answer returns exactly the empty string a good one returns. What is asked afterwards is
    whether the branch HAS an upstream now."""
    branch = await _git(run_command, ["rev-parse", "--abbrev-ref", "HEAD"], root)
    if branch == "HEAD" or not branch:
        return {"ok": False, "error": (
            "this repository is on a detached HEAD, so there is no branch to publish — its commits "
            "belong to no branch that could be put on a remote. Check out a branch first.")}
    upstream = await _git(
        run_command, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"], root)
    if upstream:
        return {"ok": False, "error": (
            f"'{branch}' is already published — it tracks {upstream}. Push sends its commits; "
            f"publishing again would re-point the branch at a different remote.")}
    remote = await _publish_remote(run_command, root)
    if not remote:
        return {"ok": False, "error": (
            f"there is no remote to publish '{branch}' to. Add one with "
            f"`git remote add origin <url>` — or, if this repository has several and none of them "
            f"is called origin, push it once from a terminal to name the one you mean.")}
    before = await _count(run_command, root, "HEAD", "--not", "--remotes")
    await _git(run_command, ["push", "-u", remote, branch], root)
    after = await _git(
        run_command, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"], root)
    if not after:
        return {"ok": False, "error": (
            f"'{branch}' was not published — it still has no upstream, so nothing of it reached "
            f"{remote}. Run `git push -u {remote} {branch}` in a terminal to see what the remote "
            f"said.")}
    return {"ok": True, "branch": branch, "upstream": after, "remote": remote, "published": before}


async def describe_repo(root: str, part: str = "", *, run_command) -> dict:
    """Everything the bar draws for one repository.

    `files`/`message` come from `describe_uncommitted`, so the list shown is the list committed and
    the suggestion is the deterministic one that module derives from the paths — it is prefilled
    into a field someone is about to press Commit on, and a model-written subject is the wrong kind
    of risk there.

    `ahead` is only counted when there IS an upstream. Without one, `rev-list --count @{u}..HEAD` is
    an error whose empty stdout would read as 0 anyway; not asking is how the caller can tell "level
    with the remote" from "there is no remote", which are different offers to make."""
    found = await describe_uncommitted(root, run_command=run_command)
    head = await _git(run_command, ["rev-parse", "--abbrev-ref", "HEAD"], root)
    detached = head == "HEAD"
    upstream = await _git(
        run_command, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"], root)
    ahead = await _count(run_command, root, f"{upstream}..HEAD") if upstream else 0
    # A branch with no upstream cannot be AHEAD of anything, and `ahead == 0` used to mean the row
    # was not in the bar at all — so work committed from this bar onto a fresh branch vanished from
    # the one screen that was watching it. What can be counted without an upstream is the commits no
    # remote has, and only where there is a remote to publish to: see `_publish_remote` for why an
    # unconditional count is the wrong shape rather than merely a slower one.
    remote = "" if (upstream or detached) else await _publish_remote(run_command, root)
    unpublished = await _count(run_command, root, "HEAD", "--not", "--remotes") if remote else 0
    # One list under one name, from whichever range applies: `@{u}..HEAD` does not exist without an
    # upstream. It is what the expanded row shows when files are not what is holding it open.
    if upstream and ahead:
        commits = await _commits(run_command, root, [f"{upstream}..HEAD"])
    elif unpublished:
        commits = await _commits(run_command, root, ["HEAD", "--not", "--remotes"])
    else:
        commits = []
    # What the person themselves put in the stash from this bar. It belongs in the bar's own answer
    # because setting work aside EMPTIES the tree — the row that offered the button disappears with
    # the change it took, and without this the work is out of sight until they think to run
    # `git stash list` in a terminal, which is the leave-the-app problem the bar exists to remove.
    # The improve loop's own brackets are not in here: a run is coming back for those itself, and a
    # button that popped one from under a live fix would put the person's work into its commit.
    aside = [{"token": e["token"], "ref": e["ref"], "message": e["message"],
              "discarded": _discarded(e["message"])}
             for e in await set_aside_entries(root, run_command=run_command) if e["by_hand"]]
    return {"part": part, "root": root,
            "branch": "" if detached else head, "detached": detached,
            "upstream": upstream, "ahead": ahead,
            "remote": remote, "unpublished": unpublished, "commits": commits,
            "files": found["files"], "message": found["message"], "set_aside": aside}


async def commit_here(root: str, message: str, paths: list[str], *, run_command) -> dict:
    """Commit `paths` under `message`, on the branch that is checked out. Nothing else happens.

    "Nothing else" is the point of this function existing next to an almost identical one. The
    autopilot's commit endpoint commits AND STARTS THE SHIFT, which is fine where it lives (the
    person pressed Start and was told what was in the way) and wrong everywhere else: there was no
    way to commit and stop.

    On the branch: the bar does not offer one, and this does not switch, create or detach. Creating
    a branch moves the shared checkout — the same working tree the engine, a running session and the
    autopilot are standing in — so a bar on every screen must not do it. What the bar does instead
    is NAME the branch on the button, which is what was missing the week a secrets cleanup was
    committed onto an unrelated feature branch. If the changes do not belong here, the answer is Set
    aside: the tree goes clean, the work is kept, and the person switches branch and pops it.

    A detached HEAD is the one checkout this refuses. A commit made there is reachable from nothing
    the moment anything moves the checkout, and Glyph's own fix runs move it."""
    head = await _git(run_command, ["rev-parse", "--abbrev-ref", "HEAD"], root)
    if head == "HEAD" or not head:
        return {"ok": False, "error": (
            "this repository is on a detached HEAD, so a commit here would not be on any branch — "
            "and the next checkout would leave it unreachable. Set aside the changes instead, then "
            "check out the branch they belong on and run `git stash pop`.")}
    res = await commit_uncommitted(root, message, run_command=run_command, paths=paths or None)
    return {**res, "branch": head} if res.get("ok") else res


async def push_repo(root: str, *, run_command) -> dict:
    """Push the checked-out branch to its upstream, and confirm from git that it went.

    Refuses rather than guesses when there is no upstream: `git push` would then either fail or —
    with `push.default = current` and `push.autoSetupRemote` — silently CREATE a remote branch
    nobody asked for. Neither belongs behind a one-word button."""
    upstream = await _git(
        run_command, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"], root)
    branch = await _git(run_command, ["rev-parse", "--abbrev-ref", "HEAD"], root)
    if not upstream:
        return {"ok": False, "error": (
            f"'{branch or 'this branch'}' has no upstream, so there is nowhere to push it. "
            f"Push it once from a terminal with `git push -u origin {branch or '<branch>'}` and the "
            f"button will work from then on.")}
    before = await _count(run_command, root, f"{upstream}..HEAD")
    if not before:
        return {"ok": False, "error": f"nothing to push — '{branch}' is level with {upstream}"}

    await _git(run_command, ["push"], root)
    # The oracle. A push refused by a protected branch, a non-fast-forward, or missing credentials
    # writes its complaint to stderr and returns the same empty stdout a successful push does.
    after = await _count(run_command, root, f"{upstream}..HEAD")
    if after:
        return {"ok": False, "error": (
            f"the push did not go through — '{branch}' is still {after} commit(s) ahead of "
            f"{upstream}. Run `git push` in a terminal to see what the remote said.")}
    return {"ok": True, "pushed": before, "upstream": upstream, "branch": branch}


async def set_work_aside(root: str, *, run_command) -> dict:
    """Put the uncommitted changes into a marked stash so the tree goes clean, and say where.

    Reports honestly in both of `set_aside`'s failing shapes, because the plausible wrong version of
    this function returns ok as soon as `git stash push` has run — and it always runs. Nothing
    stashed and a still-dirty tree look exactly like success from here, and a person told their tree
    is clean will go on to do something on top of work that is still sitting in it."""
    state = await set_aside(root, run_command=run_command, why=BY_HAND, by_hand=True)
    if state.get("error"):
        # Covers both the half-taken stash (an entry exists, the tree is still dirty — the error
        # names the ref that holds it) and the nothing-happened case. Either way this is not ok.
        return {"ok": False, "error": state["error"], "ref": state.get("ref", "")}
    if not state.get("stashed"):
        return {"ok": False, "error": "there is nothing uncommitted to set aside"}
    ref = state["ref"]
    return {"ok": True, "ref": ref, "stash_message": state["message"],
            "recover": f"git stash pop {ref}"}


def _discarded(subject: str) -> str:
    """The files a Discard took, read back out of its stash subject ("" for a plain Set aside)."""
    _, sep, rest = subject.partition(f"set aside for {DISCARDED}: ")
    return rest.strip() if sep else ""


async def discard_files(root: str, paths: list[str], *, run_command) -> dict:
    """Discard the changes to `paths` — as a Set aside of just those files, so it can be undone.

    The bar has refused a discard since it existed, for a reason that still holds: an agent may have
    made these changes while the person was away, and `git checkout --` throws away work nobody can
    get back. What changed is where this is offered — the Changes tab, beside the change itself, so
    the person has the diff in front of them — and what it does: the files go clean, the work goes
    into a marked stash (`setaside.set_aside(paths=…)`), and the bar lists it with Put back.

    Only files `git status` lists right now are taken: the paths come from the browser."""
    listed = {f["path"] for f in (await describe_uncommitted(root, run_command=run_command)).get("files", [])}
    wanted = [p for p in dict.fromkeys(paths or []) if p]
    if not wanted:
        return {"ok": False, "error": "no file was named to discard"}
    unknown = [p for p in wanted if p not in listed]
    if unknown:
        return {"ok": False, "error": f"{unknown[0]} has no uncommitted change (any more) — nothing was discarded"}
    why = f"{DISCARDED}: {', '.join(wanted)}"
    state = await set_aside(root, run_command=run_command, why=why, by_hand=True, paths=wanted)
    if state.get("error"):
        return {"ok": False, "error": state["error"], "ref": state.get("ref", "")}
    if not state.get("stashed"):
        return {"ok": False, "error": "git kept nothing aside, so nothing was discarded"}
    return {"ok": True, "discarded": wanted, "ref": state["ref"], "token": state["token"],
            "recover": f"git stash pop {state['ref']}"}


async def put_back(root: str, token: str, *, run_command) -> dict:
    """Put a set-aside the person made THEMSELVES back into `root`'s tree, by token.

    The other half of Set aside, and the reason it can stop being a command someone copies out of a
    notification: the work is listed in the bar it left from, and one press brings it back.

    Two entries it will not touch, both for the same reason — only what the person put there is
    theirs to take back on a whim:
      * an entry with no BY_HAND_TAG, which is a fix run's bracket. That run gives it back itself,
        and popping it from underneath means the run's own commit carries their work into a PR.
      * a plain `git stash` of their own, which carries no MARKER at all and is not Glyph's.

    A pop that does not complete is reported and the entry is KEPT, exactly as everywhere else in
    this module: a kept stash can be recovered by hand and a dropped one cannot."""
    if not token:
        return {"ok": False, "error": "no set-aside was named"}
    found = await set_aside_entries(root, run_command=run_command)
    mine = [e for e in found if e["token"] == token and e["by_hand"]]
    if not mine:
        # Two refusals, and they are told apart on purpose: "it is not here" and "it is here and it
        # is not yours to take" send a person to completely different places.
        if any(e["token"] == token for e in found):
            return {"ok": False, "error": (
                f"set-aside {token} belongs to a fix run, and that run puts it back itself when it "
                f"finishes. Taking it from underneath would leave your work in the tree the fix is "
                f"standing in, where its own commit would carry it into a PR.")}
        return {"ok": False, "error": (
            f"there is no set-aside {token} in this repository's stash list any more — it may "
            f"already have been put back, or dropped with `git stash drop`.")}
    back = await give_back(mine[0], root, run_command=run_command)
    if back.get("restored"):
        return {"ok": True, "restored": True, "token": token}
    return {"ok": False, "restored": False, "ref": back.get("ref", ""),
            "error": back.get("error") or "git would not put it back, and it is still in the stash"}


# ---- the Changes tab: what a file's change IS, and a message written from it --------------------

#: The most of one file's change the tab is sent. A lockfile rewrite runs to megabytes; the head of
#: it says what happened, and the tab says it was cut.
MAX_DIFF_CHARS = 200_000
#: What the message suggestion is shown of the changes, across every file picked.
MAX_SUGGEST_CHARS = 24_000


async def file_diff(root: str, path: str, *, run_command, whole: bool = False) -> dict:
    """{path, code, diff, binary, truncated} for ONE file the repository has uncommitted — the diff
    against HEAD (staged and unstaged together, as a commit from the tab takes both), or the whole
    file as added when git does not track it yet.

    `whole` asks for the WHOLE file around the change (every unchanged line as context), so the tab
    can show the file as it now reads with the change marked in it, as an editor does.

    Only a file `git status` lists right now is answered: the tab can show what is waiting to be
    committed, and nothing else in the folder — `path` comes from the browser."""
    listed = (await describe_uncommitted(root, run_command=run_command)).get("files", [])
    row = next((f for f in listed if f["path"] == path), None)
    if row is None:
        return {"ok": False, "error": "that file has no uncommitted change (any more)"}
    code = row["code"]
    full = os.path.realpath(os.path.join(root, path))
    if "?" in code:
        try:
            with open(full, "rb") as f:
                raw = f.read(MAX_DIFF_CHARS + 1)
        except OSError as exc:
            return {"ok": False, "error": f"could not read it: {exc.strerror or exc}"}
        if b"\0" in raw[:8000]:
            return {"ok": True, "path": path, "code": code, "diff": "", "binary": True, "truncated": False}
        text = raw[:MAX_DIFF_CHARS].decode("utf-8", "replace")
        lines = text.splitlines()
        diff = f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n" + "".join(f"+{l}\n" for l in lines)
        return {"ok": True, "path": path, "code": code, "diff": diff, "binary": False,
                "truncated": len(raw) > MAX_DIFF_CHARS}
    context = ["--unified=1000000"] if whole else []
    diff = await run_command(["git", "diff", "HEAD", "--no-color", *context, "--", path], root)
    if not diff.strip():
        # A repository with no commit yet has no HEAD: what is staged is the whole change.
        diff = await run_command(["git", "diff", "--cached", "--no-color", *context, "--", path], root)
    binary = "Binary files" in diff[:2000] and "@@" not in diff[:2000]
    return {"ok": True, "path": path, "code": code, "diff": "" if binary else diff[:MAX_DIFF_CHARS],
            "binary": binary, "truncated": len(diff) > MAX_DIFF_CHARS}


SUGGEST_PROMPT = (
    "Write a git commit message for the change below. English. First line: a Conventional Commits "
    "subject — `type(scope): summary`, imperative, at most 72 characters (types: feat, fix, refactor, "
    "docs, test, chore, build, ci, perf, style). Then a blank line and one to five short lines "
    "saying what changed and, where the change shows it, why. Say only what the diff shows. Output "
    "the message and nothing else — no code fence, no preamble.")


async def suggest_commit_message(root: str, paths: list[str], llm, *, run_command) -> dict:
    """A commit message written by a model from what the picked files' changes actually are — the
    tab's "Suggest message" button. The path-derived one (`suggest_message`) stays the prefill: this
    costs a model call and some seconds, so it runs when asked, never on opening the tab."""
    parts: list[str] = []
    used = 0
    for p in paths:
        d = await file_diff(root, p, run_command=run_command)
        if not d.get("ok"):
            continue
        body = "(binary file)" if d["binary"] else d["diff"]
        piece = f"=== {d['code'].strip() or 'M'} {p}\n{body}\n"
        if used + len(piece) > MAX_SUGGEST_CHARS:
            parts.append(f"=== {d['code'].strip() or 'M'} {p}\n(diff left out: the change is long)\n")
            continue
        parts.append(piece)
        used += len(piece)
    if not parts:
        return {"ok": False, "error": "none of those files has an uncommitted change"}
    turn = await llm.complete([{"role": "system", "content": SUGGEST_PROMPT},
                               {"role": "user", "content": "".join(parts)}], tools=[])
    text = _clean_message(getattr(turn, "content", "") or "")
    if not text:
        return {"ok": False, "error": "the model answered with no message"}
    return {"ok": True, "message": text}


def _clean_message(text: str) -> str:
    """The message the model meant: thinking tags, a code fence and blank edges taken off."""
    import re
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    fence = re.match(r"^```[a-z]*\n(.*?)\n```$", text, flags=re.S)
    if fence:
        text = fence.group(1).strip()
    return text
