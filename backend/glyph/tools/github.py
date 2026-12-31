from typing import Literal, Optional

from pydantic import BaseModel, Field

from glyph.tools.base import Tool


def _derive_title(body: str | None, limit: int = 80) -> str:
    """Best-effort title from an issue body, for when a (weak) model fills in body but forgets
    title. Prefer the first substantive line (skipping markdown heading markers and generic
    one-word headings like '## Problem'); fall back to the first non-empty line."""
    lines = [raw.strip().lstrip("#").strip() for raw in (body or "").splitlines()]
    for line in lines:
        if len(line.split()) >= 4:  # a real sentence, not "Problem"/"Summary"
            return line[:limit].rstrip() + ("…" if len(line) > limit else "")
    for line in lines:
        if line:
            return line[:limit]
    return ""


#: The actions that publish text on GitHub, and which of their fields carry it.
_WRITES_TEXT = {"comment_issue": ("body",), "comment_pr": ("body",), "review_pr": ("body",),
                "create_issue": ("title", "body"), "open_pr": ("title", "body"),
                "close_issue": ("comment", "body"), "reopen_issue": ("comment", "body")}


def _english_refusal(args) -> str | None:
    """Everything the tool publishes on GitHub is English, whatever language the person speaks —
    GitHub is read by everyone (glyph/tools/english_check.py). Each text is judged alone and a title
    with its body together, so a short title rides on its body's verdict."""
    from glyph.tools.english_check import english_refusal
    fields = _WRITES_TEXT.get(args.action)
    if not fields:
        return None
    texts = {f: getattr(args, f, None) for f in fields}
    for field, text in texts.items():
        said = english_refusal(text, what="title" if field == "title" else "text")
        if said:
            return said
    return english_refusal("\n\n".join(t for t in texts.values() if t))


class GithubArgs(BaseModel):
    action: Literal["clone", "status", "sync", "push", "open_pr", "pr_status",
                    "list_issues", "read_issue", "comment_issue", "create_issue",
                    "list_prs", "read_pr", "comment_pr", "review_pr",
                    "close_issue", "reopen_issue", "merge_pr"] = Field(
        ..., description="clone/status/sync/push/open_pr/pr_status; list_issues/read_issue and "
                         "list_prs/read_pr read a repo's issues/PRs; comment_issue/create_issue/"
                         "comment_pr/review_pr post to GitHub; close_issue/reopen_issue close or "
                         "reopen an issue and merge_pr merges a pull request on GitHub (all "
                         "writes approval-gated).")
    slug: Optional[str] = Field(default=None, description="Repo slug (owner__name) for a "
                                "registered repo. Use `status`/`list` in the Repos panel to see it.")
    url: Optional[str] = Field(default=None, description="GitHub HTTPS URL, for action=clone.")
    branch: Optional[str] = Field(default=None, description="Branch to push (defaults to the "
                                  "current branch).")
    title: Optional[str] = Field(default=None, description="PR title (open_pr) or issue title "
                                 "(create_issue).")
    body: Optional[str] = Field(default=None, description="PR body (open_pr), comment text "
                                "(comment_issue), or issue body (create_issue).")
    base: Optional[str] = Field(default=None, description="PR base branch (defaults to the repo's "
                                "default branch).")
    number: Optional[int] = Field(default=None, description="Issue number, for read_issue/comment_issue.")
    state: Optional[str] = Field(default="open", description="Issue state filter for list_issues "
                                 "(open/closed/all).")
    labels: Optional[list[str]] = Field(default=None, description="Labels to attach, for create_issue.")
    event: Optional[str] = Field(default=None, description="Review verdict for review_pr: "
                                 "approve | request_changes | comment.")
    reason: Optional[str] = Field(default=None, description="Why close_issue closes it: "
                                  "completed (default) | not_planned.")
    comment: Optional[str] = Field(default=None, description="Optional comment posted with "
                                   "close_issue/reopen_issue.")
    method: Optional[str] = Field(default=None, description="merge_pr method: merge | squash | "
                                  "rebase (defaults to what the repo allows, merge commit first).")


class GithubTool(Tool):
    name = "github"
    description = ("Work with GitHub repos as the Glyph bot: clone, status, sync (pull), push the "
                  "current branch, open_pr; issues (list_issues, read_issue, comment_issue, "
                  "create_issue, close_issue to close an issue as completed/not_planned, "
                  "reopen_issue); pull requests (list_prs, read_pr, comment_pr, review_pr, "
                  "merge_pr to merge a pull request on GitHub). Do code edits with `files`/`shell` "
                  "inside the clone; commits happen automatically on your task branch. To close an "
                  "issue or merge a PR, call close_issue / merge_pr — a comment saying it is closed "
                  "or merged is refused until GitHub reports it, and pushing a PR's work straight "
                  "onto its base branch is refused. Outward actions (push/open_pr/comments/"
                  "create_issue/close_issue/reopen_issue/merge_pr) may be gated — the user is asked "
                  "to approve before Glyph publishes. Write every issue and PR title, body, "
                  "comment and review in English — GitHub is read by everyone — even when you "
                  "answer the user in another language; text that is not English is refused.")
    args_model = GithubArgs

    def __init__(self):
        self.manager = None     # RepoManager, set per run by the engine
        self.approver = None    # async (slug, action, detail) -> bool, set per run
        self.base_dir = ""      # the run's working directory, set per run by the engine

    async def resolve_slug(self, slug: str | None) -> str | None:
        """The repository this call is about: the one named, or the one we are standing in.

        A session on a multi-repo project is scoped to one part, and a part IS a repository. The
        model had to name `owner__name` on every call, which it can only obtain by listing repos
        first, so the obvious call in the obvious place failed with "needs a slug".

        An explicit slug always wins — reaching into another repository is a real thing to want.
        The inference is by containment, not by prefix: `/x/repo-old` is not inside `/x/repo`, and
        `os.path.commonpath` decides that rather than a string comparison. The longest match wins,
        so a repository nested inside another resolves to the inner one."""
        if slug or not self.base_dir or self.manager is None:
            return slug
        import os
        try:
            here = os.path.realpath(self.base_dir)
        except OSError:
            return None
        best, best_len = None, -1
        for row in await self.manager.db.list_github_repos():
            lp = str(row.get("local_path") or "")
            if not lp:
                continue
            try:
                root = os.path.realpath(lp)
                if os.path.commonpath([here, root]) != root:
                    continue
            except (OSError, ValueError):       # different drives, or an unresolvable path
                continue
            if len(root) > best_len:
                best, best_len = str(row.get("slug") or ""), len(root)
        return best or None

    async def _gate(self, slug, action, detail) -> bool:
        # Fail closed: an unwired approver must never mean "auto-approve" a push/PR.
        if self.approver is None:
            return False
        return bool(await self.approver(slug, action, detail))

    async def run(self, args: GithubArgs) -> dict:
        if self.manager is None:
            return {"ok": False, "error": "GitHub is not available in this context"}
        try:
            if args.action == "clone":
                if not args.url:
                    return {"ok": False, "error": "clone needs a url"}
                row = await self.manager.add_and_clone(args.url)
                return {"ok": True, "slug": row["slug"], "local_path": row["local_path"],
                        "default_branch": row["default_branch"]}
            slug = await self.resolve_slug(args.slug)
            if not slug:
                return {"ok": False, "error": f"{args.action} needs a slug"}
            args = args.model_copy(update={"slug": slug})
            lang = _english_refusal(args)
            if lang:
                return {"ok": False, "error": lang}
            if args.action == "status":
                return await self.manager.status(args.slug)
            if args.action == "sync":
                return await self.manager.sync(args.slug)
            if args.action == "pr_status":
                return await self.manager.pr_status(args.slug)
            if args.action == "push":
                if args.branch is not None:
                    from glyph.github.manager import push_refspec_error
                    error = push_refspec_error(args.branch)
                    if error:
                        return {"ok": False, "error": error}
                # Never merge around a PR: landing its head on its base by push leaves the PR open
                # and GitHub's record wrong. Checked before the gate — nobody is asked to approve it.
                around = await self.manager.pr_merged_around(args.slug, args.branch)
                if around:
                    from glyph.agent.github_gate import push_refusal
                    return {"ok": False, "error": push_refusal(around)}
                if not await self._gate(args.slug, "push", args.branch or "current branch"):
                    return {"ok": False, "error": "push not approved by the user"}
                return await self.manager.push(args.slug, args.branch)
            if args.action == "open_pr":
                if not args.title:
                    return {"ok": False, "error": "open_pr needs a title"}
                if not await self._gate(args.slug, "open_pr", args.title):
                    return {"ok": False, "error": "PR not approved by the user"}
                return await self.manager.open_pr(args.slug, args.title, args.body, args.base)
            if args.action == "list_issues":
                return await self.manager.list_issues(args.slug, args.state or "open")
            if args.action == "read_issue":
                if args.number is None:
                    return {"ok": False, "error": "read_issue needs a number"}
                return await self.manager.read_issue(args.slug, args.number)
            if args.action == "comment_issue":
                if args.number is None or not args.body:
                    return {"ok": False, "error": "comment_issue needs a number and body"}
                claim = await self._claim_refusal(args.slug, args.number, args.body, target="issue")
                if claim:
                    return {"ok": False, "error": claim}
                if not await self._gate(args.slug, "comment_issue", f"#{args.number}"):
                    return {"ok": False, "error": "comment not approved by the user"}
                return await self.manager.comment_issue(args.slug, args.number, args.body)
            if args.action == "create_issue":
                # Weak models often fill in body + labels but forget the title — derive one from the
                # body rather than failing the whole issue.
                title = args.title or _derive_title(args.body)
                if not title:
                    return {"ok": False, "error": "create_issue needs a title or a body to derive one from"}
                if not await self._gate(args.slug, "create_issue", title):
                    return {"ok": False, "error": "issue not approved by the user"}
                return await self.manager.create_issue(args.slug, title, args.body, args.labels)
            if args.action == "list_prs":
                return await self.manager.list_prs(args.slug, args.state or "open")
            if args.action == "read_pr":
                if args.number is None:
                    return {"ok": False, "error": "read_pr needs a number"}
                return await self.manager.read_pr(args.slug, args.number)
            if args.action == "comment_pr":
                if args.number is None or not args.body:
                    return {"ok": False, "error": "comment_pr needs a number and body"}
                claim = await self._claim_refusal(args.slug, args.number, args.body, target="pr")
                if claim:
                    return {"ok": False, "error": claim}
                if not await self._gate(args.slug, "comment_pr", f"#{args.number}"):
                    return {"ok": False, "error": "comment not approved by the user"}
                return await self.manager.comment_pr(args.slug, args.number, args.body)
            if args.action == "close_issue":
                return await self._close_issue(args)
            if args.action == "reopen_issue":
                return await self._reopen_issue(args)
            if args.action == "merge_pr":
                return await self._merge_pr(args)
            if args.action == "review_pr":
                if args.number is None or not args.event:
                    return {"ok": False, "error": "review_pr needs a number and event"}
                if not await self._gate(args.slug, "review_pr", f"#{args.number} {args.event}"):
                    return {"ok": False, "error": "review not approved by the user"}
                return await self.manager.review_pr(args.slug, args.number, args.event, args.body or "")
        except KeyError as exc:
            return {"ok": False, "error": f"unknown repo: {exc}"}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return {"ok": False, "error": f"unknown action: {args.action}"}

    # --- closing writes: each goes through the same `_gate` as every other outward write, and the
    # result is what GitHub reports AFTER the write, never what we asked for. ---
    async def _close_issue(self, args: GithubArgs) -> dict:
        from glyph.github.guards import CLOSE_REASONS
        if args.number is None:
            return {"ok": False, "error": "close_issue needs a number"}
        key = (args.reason or "completed").strip().lower().replace(" ", "_")
        if key not in CLOSE_REASONS:
            return {"ok": False, "error": f"close_issue reason must be one of: "
                                          f"{', '.join(CLOSE_REASONS)} (got {args.reason!r})"}
        comment = args.comment or args.body or None
        # The close makes "closed" true as it posts; a merge it mentions must already be true.
        claim = await self._claim_refusal(args.slug, args.number, comment, target="closing")
        if claim:
            return {"ok": False, "error": claim}
        if not await self._gate(args.slug, "close_issue", f"#{args.number} ({key})"):
            return {"ok": False, "error": "closing the issue was not approved by the user"}
        res = await self.manager.close_issue(args.slug, args.number, comment=comment,
                                             reason=CLOSE_REASONS[key])
        if not res.get("ok"):
            return res
        return await self._issue_answer(args.slug, args.number, want="CLOSED")

    async def _reopen_issue(self, args: GithubArgs) -> dict:
        if args.number is None:
            return {"ok": False, "error": "reopen_issue needs a number"}
        if not await self._gate(args.slug, "reopen_issue", f"#{args.number}"):
            return {"ok": False, "error": "reopening the issue was not approved by the user"}
        res = await self.manager.reopen_issue(args.slug, args.number,
                                              comment=args.comment or args.body or None)
        if not res.get("ok"):
            return res
        return await self._issue_answer(args.slug, args.number, want="OPEN")

    async def _issue_answer(self, slug: str, number: int, *, want: str) -> dict:
        st = await self.manager.issue_state(slug, number)
        if not st.get("ok"):
            return {"ok": False, "error": f"GitHub accepted the request but #{number}'s state could "
                                          f"not be read back: {st.get('error')}"}
        if st.get("state") != want:
            return {"ok": False, "error": f"GitHub still reports issue #{number} as "
                                          f"{st.get('state') or 'unknown'}", "state": st.get("state")}
        return {"ok": True, "slug": slug, "number": number, "state": st.get("state"),
                "state_reason": st.get("state_reason")}

    async def _merge_pr(self, args: GithubArgs) -> dict:
        from glyph.github.guards import checks_summary, choose_merge_method, merge_refusal
        if args.number is None:
            return {"ok": False, "error": "merge_pr needs a number"}
        facts = await self.manager.pr_merge_facts(args.slug, args.number)
        if not facts.get("ok"):
            return facts
        pr = facts["pr"]
        refusal = merge_refusal(pr)
        if refusal:
            return {"ok": False, "error": refusal}
        method, err = choose_merge_method(args.method, await self.manager.merge_settings(args.slug))
        if err:
            return {"ok": False, "error": err}
        checks = checks_summary(pr.get("statusCheckRollup"))
        detail = f"#{args.number} {pr.get('headRefName')} → {pr.get('baseRefName')} ({method})"
        if not await self._gate(args.slug, "merge_pr", detail):
            return {"ok": False, "error": "merging the PR was not approved by the user"}
        # The Improve board's own merge path, minus the branch deletion: a PR the agent merges may
        # come from a branch someone still works on, and deleting it is not part of merging.
        res = await self.manager.merge_pr(args.slug, args.number, strategy=method,
                                          delete_branch=False)
        if not res.get("ok"):
            return {**res, "checks": checks}
        after = await self.manager.pr_merge_facts(args.slug, args.number)
        now = (after.get("pr") or {}) if after.get("ok") else {}
        state = str(now.get("state") or "").upper()
        if state != "MERGED":
            return {"ok": False, "checks": checks, "state": state or None,
                    "error": f"GitHub reports PR #{args.number} as {state or 'unreadable'} after "
                             f"the merge request — it is not merged"}
        return {"ok": True, "slug": args.slug, "number": args.number, "state": state,
                "method": method, "merge_sha": (now.get("mergeCommit") or {}).get("oid"),
                "base": now.get("baseRefName") or pr.get("baseRefName"),
                "checks": checks,
                "note": "checks are reported, not waited for — verification is local"}

    async def _claim_refusal(self, slug: str, number: int, text: str | None, *,
                             target: str) -> str | None:
        """Why `text` may not be posted: it says the issue/PR is closed or merged while GitHub,
        asked now, says otherwise. None when it claims nothing (the common case — no read at all)
        or its claim is true. A state GitHub cannot report refuses too: the claim is unverified.

        `target` is what the text is posted on: "issue", "pr", or "closing" (close_issue's own
        comment, which the close itself makes true — only its merge claims are checked)."""
        from glyph.github.guards import closing_claims, referenced_numbers
        kinds = closing_claims(text)
        if not kinds:
            return None
        if "slash" in kinds:
            return ("refused: a '/close' or '/merge' comment does nothing on GitHub. Call "
                    "close_issue / reopen_issue / merge_pr instead.")
        own: dict | None = None

        async def own_state() -> str | None:
            nonlocal own
            if own is None:
                own = (await self.manager.pr_state(slug, number) if target == "pr"
                       else await self.manager.issue_state(slug, number))
            return own.get("state") if own.get("ok") else None

        if "closed" in kinds and target != "closing":
            state = await own_state()
            if state not in ("CLOSED", "MERGED"):
                what, act = ("PR", "merge_pr") if target == "pr" else ("issue", "close_issue")
                return (f"refused: this comment says {what} #{number} is closed/resolved, but GitHub "
                        f"reports it as {state or 'unreadable'}. Call {act} first (close_issue "
                        f"takes a comment and posts it as it closes), or say what is actually done.")
        if "merged" in kinds:
            if target == "pr" and await own_state() == "MERGED":
                return None
            refs = [n for n in referenced_numbers(text) if n != number]
            states = {}
            for n in refs:
                st = await self.manager.pr_state(slug, n)
                states[n] = st.get("state") if st.get("ok") else None
                if states[n] == "MERGED":
                    return None
            if not refs and target == "issue" and await own_state() == "CLOSED":
                return None
            said = ", ".join(f"#{n} is {s or 'unreadable'}" for n, s in states.items())
            which = said or (f"#{number} is {await own_state() or 'unreadable'}"
                             if target == "pr" else "no merged PR is referenced")
            return (f"refused: this comment says a PR is merged, but GitHub reports: {which}. "
                    f"Merge it with merge_pr first, or say what is actually done.")
        return None
