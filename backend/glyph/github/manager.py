"""Clone/push/PR against GitHub as the Glyph bot. No model contact.

Auth: each call gets the token of the repository it acts on (github/app_auth.py: the
GitHub App covering it, else the bot PAT), injected per invocation — git network calls
carry it as an `http.extraheader` in `GIT_CONFIG_*` environment entries (never written
to the remote URL or disk); `gh` gets it via the GH_TOKEN env var. It never appears in argv.
"""
from __future__ import annotations

import json

import asyncio
import base64
import os
import re
import shutil
from datetime import datetime, timezone
from typing import Awaitable, Callable


#: The three spellings of the same repository. A developer who already has the code checked out
#: almost always has an SSH remote — it is what GitHub's own clone button offers and what
#: `git remote -v` prints — so reading only the HTTPS form meant a repository sitting on disk could
#: not be recognised as a GitHub repository at all. The slug is identical across all three, so an
#: adopted repo and a cloned one are the same registered repo rather than two.
#:
#: `github.com` is anchored on both sides in every alternative: `git@github.com.evil.net:` is not
#: GitHub, and matching it would hand somebody else's host our token.
_URL_RE = re.compile(
    r"^(?:https://github\.com/"                 # https://github.com/owner/name
    r"|git@github\.com:"                        # git@github.com:owner/name
    r"|ssh://git@github\.com/)"                 # ssh://git@github.com/owner/name
    r"([^/]+)/([^/]+?)(?:\.git)?/?$")


def parse_repo_url(url: str) -> tuple[str, str, str]:
    m = _URL_RE.match((url or "").strip())
    if not m:
        raise ValueError(f"not a GitHub HTTPS URL: {url!r}")
    owner, name = m.group(1), m.group(2)
    return owner, name, f"{owner}__{name}"


def _valid_ref_name(ref: str, *, allow_head: bool = False) -> bool:
    """The ref-name rules relevant to a push refspec, without invoking git.

    In particular, a leading dash is not a branch/ref name: once it reaches ``git push`` after the
    remote it is parsed as an option (``--mirror`` pushes every ref).  The other checks are the
    git-check-ref-format rules for the characters and path components Git does not permit.
    """
    if not ref or ref == "@" or (ref == "HEAD" and not allow_head) or ref.startswith("-"):
        return False
    if ref.startswith("/") or ref.endswith(("/", ".")) or "//" in ref:
        return False
    if ".." in ref or "@{" in ref:
        return False
    if any(ord(c) < 32 or ord(c) == 127 or c in " ~^:?*[\\" for c in ref):
        return False
    return all(part and not part.startswith(".") and not part.endswith(".lock")
               for part in ref.split("/"))


def _valid_push_source(source: str, *, revision: bool) -> bool:
    if _valid_ref_name(source, allow_head=True):
        return True
    if not revision or not source or source.startswith("-") or ".." in source:
        return False
    # With an explicit destination, git also permits a revision expression as <src> (for example
    # HEAD~1 or master@{2}).  It is still one argv item; reject whitespace/control and ref
    # metacharacters rather than trying to interpret revision syntax here.
    return not any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c in "?*[\\" for c in source)


def push_refspec_error(refspec) -> str | None:
    """Return an error for a value that is not a safe push refspec, or None when it is valid.

    A push accepts ``[+]src[:dst]``.  The destination, when present, must be a ref name; the source
    may additionally be a revision expression.  Empty source/destination have git's deletion/no-op
    meanings.  Checking this before argv construction keeps option-like input out of ``git push``.
    """
    if not isinstance(refspec, str) or not refspec:
        return f"invalid push branch/refspec {refspec!r}"
    spec = refspec[1:] if refspec.startswith("+") else refspec
    if not spec or spec.startswith("-") or spec.count(":") > 1:
        return f"invalid push branch/refspec {refspec!r}"
    source, colon, destination = spec.partition(":")
    if colon:
        if not source and not destination:
            return f"invalid push branch/refspec {refspec!r}"
        if source and not _valid_push_source(source, revision=True):
            return f"invalid push branch/refspec {refspec!r}"
        if destination and not _valid_ref_name(destination):
            return f"invalid push branch/refspec {refspec!r}"
    elif not _valid_push_source(spec, revision=False):
        return f"invalid push branch/refspec {refspec!r}"
    return None


def _en(text):
    """Text Glyph publishes on GitHub, English by construction: paragraphs that are not English are
    replaced with a plain English note (glyph.tools.english_check.english_body). The github tool
    refuses such text before it gets here; this is for everything Glyph writes on its own —
    autopilot issues, delivery PRs, board comments."""
    from glyph.tools.english_check import english_body
    return english_body(text) if text else text


def _en_title(title, fallback):
    from glyph.tools.english_check import english_subject
    return english_subject(title or "", fallback)


def gh_available() -> bool:
    return shutil.which("gh") is not None


async def _default_runner(program, args, cwd, env):
    proc = await asyncio.create_subprocess_exec(
        program, *args, cwd=cwd,
        env={**os.environ, **(env or {})},
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    async with asyncio.timeout(120):
        out, err = await proc.communicate()
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


#: `gh` subcommands that resolve the signed-in USER. An app's installation token is no user, so these
#: fail with one ("Resource not accessible by integration"); the caller is told instead.
NEEDS_USER = {("pr", "status")}


class _PatOnly:
    """The old shape — one personal access token for every repository."""

    def __init__(self, getter: Callable[[], str]):
        self._getter = getter

    async def token_for(self, url_or_slug: str) -> str:
        return self._getter() or ""

    def identity_for(self, url_or_slug: str) -> tuple[str, int] | None:
        return None

    def pat(self) -> str:
        return self._getter() or ""


class RepoManager:
    def __init__(self, db, token_getter, workspace: str, *,
                 runner: Callable[..., Awaitable[tuple[int, str, str]]] | None = None):
        """`token_getter` is a `GithubAuth` (a token per repository: the app covering it, else the
        PAT) or, as before, a zero-argument callable returning the PAT for every repository."""
        self.db = db
        self.auth = token_getter if hasattr(token_getter, "token_for") else _PatOnly(token_getter)
        self.workspace = workspace
        self._run = runner or _default_runner

    # --- auth helpers ---
    @staticmethod
    def _auth_env(token: str) -> dict:
        """The auth header as `GIT_CONFIG_*` environment entries, appended after any the process
        already has: never in argv (which `ps` shows every process on the machine), never written to
        a remote URL or a `.git/config` (a `clone -c` would persist it; the environment is not)."""
        basic = base64.b64encode(f"x-access-token:{token or ''}".encode()).decode()
        try:
            n = max(0, int(os.environ.get("GIT_CONFIG_COUNT") or 0))
        except ValueError:
            n = 0
        return {"GIT_CONFIG_COUNT": str(n + 1), f"GIT_CONFIG_KEY_{n}": "http.extraheader",
                f"GIT_CONFIG_VALUE_{n}": f"Authorization: Basic {basic}"}

    async def _git(self, cwd: str | None, *args: str) -> tuple[int, str, str]:
        return await self._run("git", list(args), cwd, None)

    async def _git_auth(self, cwd: str | None, *args: str, url: str) -> tuple[int, str, str]:
        """A network git op as the credential of the repository at `url` (a URL or slug): the auth
        header rides in this invocation's environment, never in argv, a remote or on disk."""
        token = await self.auth.token_for(url)
        return await self._run("git", list(args), cwd, self._auth_env(token))

    async def _gh(self, cwd: str | None, *args: str, url: str) -> tuple[int, str, str]:
        """`gh` as the credential of the repository at `url` (a URL or slug)."""
        return await self._run("gh", list(args), cwd, {"GH_TOKEN": await self.auth.token_for(url)})

    def identity_for(self, url_or_slug: str) -> tuple[str, int] | None:
        """The bot account a repository's work is done as (login, id), or None."""
        return self.auth.identity_for(url_or_slug)

    def _repos_dir(self) -> str:
        return os.path.join(self.workspace, "repos")

    # --- operations ---
    async def add_and_clone(self, url, default_branch=None, push_policy="gated_pr",
                            project_id=None, autonomy_level="propose") -> dict:
        owner, name, slug = parse_repo_url(url)
        existing = await self.db.get_github_repo(slug)
        if existing:
            return existing
        clean_url = f"https://github.com/{owner}/{name}"
        os.makedirs(self._repos_dir(), exist_ok=True)
        local_path = os.path.join(self._repos_dir(), slug)
        rc, _out, err = await self._git_auth(self._repos_dir(), "clone", clean_url, local_path, url=clean_url)
        if rc != 0:
            raise RuntimeError(err.strip() or "git clone failed")
        if not default_branch:
            default_branch = await self._detect_default_branch(local_path)
        await self.db.add_github_repo(slug, clean_url, local_path, default_branch,
                                      push_policy, project_id, autonomy_level)
        return await self.db.get_github_repo(slug)

    async def adopt_local(self, local_path: str, project_id: str | None = None,
                          push_policy: str = "gated_pr", autonomy_level: str = "propose"):
        """Register a repository that is ALREADY checked out, in the folder the user works in.

        A multi-repo project's parts are directories the user cloned themselves. Cloning them again
        into Glyph's workspace would leave two copies of every repository — the scan reading one
        while Glyph commits in the other — so this registers the folder as it stands. Everything
        else here already resolves `local_path` off the row for each operation; only
        `add_and_clone` forces a workspace path, so no clone is the entire difference.

        The URL is READ from the folder's own `origin` rather than typed. Returns None, never
        raises, when the folder has no origin or points somewhere that is not GitHub: a part with
        no GitHub side is an ordinary state, not a failure, and this is called over every part of a
        project at once."""
        rc, out, _err = await self._git(local_path, "remote", "get-url", "origin")
        if rc != 0 or not out.strip():
            return None
        try:
            owner, name, slug = parse_repo_url(out.strip())
        except ValueError:
            return None
        existing = await self.db.get_github_repo(slug)
        if existing:
            return existing
        default_branch = await self._detect_default_branch(local_path)
        await self.db.add_github_repo(slug, f"https://github.com/{owner}/{name}", local_path,
                                      default_branch, push_policy, project_id, autonomy_level)
        return await self.db.get_github_repo(slug)

    async def _detect_default_branch(self, local_path: str) -> str:
        """What this repository's default branch IS, read rather than assumed.

        `refs/remotes/origin/HEAD` is written by `clone` or an explicit `remote set-head`, so a
        working copy someone cloned themselves — every ADOPTED repository — usually has none. The
        fallback used to answer "main" outright, which is a guess about somebody else's repository
        and, when wrong, opens pull requests against a branch that does not exist.

        A repository with exactly one remote branch has already answered the question. Only a
        genuinely ambiguous one falls through, and there "main" is the last resort it always was."""
        rc, out, _ = await self._git(local_path, "symbolic-ref", "refs/remotes/origin/HEAD")
        if rc == 0 and out.strip():
            return out.strip().rsplit("/", 1)[-1]
        rc, out, _ = await self._git(local_path, "branch", "-r", "--format=%(refname:short)")
        if rc == 0:
            # `origin/HEAD -> origin/x` is a pointer, not a branch; counting it would make a
            # one-branch repository look like two and send it to the fallback.
            names = [ln.strip() for ln in out.splitlines() if ln.strip() and "->" not in ln]
            heads = [n.split("/", 1)[1] for n in names if n.startswith("origin/") and "/" in n]
            if len(heads) == 1:
                return heads[0]
        return "main"

    async def _require(self, slug: str) -> dict:
        repo = await self.db.get_github_repo(slug)
        if not repo:
            raise KeyError(f"unknown repo {slug!r}")
        return repo

    async def _current_branch(self, local_path: str) -> str:
        rc, out, _ = await self._git(local_path, "rev-parse", "--abbrev-ref", "HEAD")
        return out.strip() if rc == 0 else "HEAD"

    async def status(self, slug) -> dict:
        repo = await self._require(slug)
        rc, out, err = await self._git(repo["local_path"], "status", "--porcelain", "-b")
        if rc != 0:
            return {"ok": False, "error": err.strip() or "git status failed"}
        return {"ok": True, "slug": slug,
                "branch": await self._current_branch(repo["local_path"]),
                "dirty": bool([l for l in out.splitlines() if l and not l.startswith("##")])}

    async def _has_upstream(self, lp: str, branch: str) -> bool:
        """Does origin carry this branch? Read from the remote-tracking ref, which the fetch above
        has just refreshed."""
        rc, out, _err = await self._git(lp, "rev-parse", "--verify", "--quiet", f"origin/{branch}")
        return rc == 0 and bool((out or "").strip())

    async def sync(self, slug) -> dict:
        """Two-way sync of the current branch: fetch origin, rebase local commits onto it (so you stay
        current AND keep your commits), then push. A dirty tree blocks it; a conflicting rebase is
        aborted and reported (never left half-applied). Push failure (e.g. no write access / branch
        protection) is surfaced but doesn't fail the pull."""
        repo = await self._require(slug)
        lp = repo["local_path"]
        rc, out, _ = await self._git(lp, "status", "--porcelain")
        if rc == 0 and out.strip():
            return {"ok": False, "error": "working tree has uncommitted changes — commit or stash them first"}
        branch = await self._current_branch(lp)
        rc, _o, err = await self._git_auth(lp, "fetch", "origin", url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or "git fetch failed"}
        # A branch the remote does not have is nothing to sync, not a failure. This always used to be
        # the repository's default branch, which by construction has an upstream — a nominated
        # working line need not: a line whose push was refused is still stored, so the pre-shift sync
        # met `git rebase origin/beta`, failed with "invalid upstream", and took the whole shift with
        # it. Fetch first, so a line that HAS just appeared on the remote is seen.
        if not await self._has_upstream(lp, branch):
            return {"ok": True, "branch": branch, "pulled": False, "pushed": False,
                    "note": f"'{branch}' is not on origin yet — nothing to sync"}
        # autoStash is kept as belt and braces. The guard above used to let a LEFTOVER atlas
        # through while `git rebase` refuses any dirty tree at all, so the pull silently never
        # landed on a clone whose docs/atlas had been touched (observed: after merging a PR from
        # Glyph, the clone stayed a commit behind and the next fix branched off a stale base). The
        # exemption is gone, so that gap is closed at the guard — but a tree that turns dirty
        # between the two calls would reopen it, and an autostash is restored by `rebase --abort`
        # too, so the failure path is unchanged either way.
        rc, _o, rerr = await self._git(lp, "-c", "rebase.autoStash=true",
                                       "rebase", f"origin/{branch}")   # replays local commits onto origin
        if rc != 0:
            await self._git(lp, "rebase", "--abort")
            # Report what git said. This used to claim "diverged with conflicts" for every failure,
            # including a dirty tree — sending you to look for a conflict that was never there.
            detail = rerr.strip().splitlines()[-1] if rerr.strip() else "resolve manually"
            return {"ok": False, "error": f"could not rebase '{branch}' onto origin: {detail}"}
        rc, _o, perr = await self._git_auth(lp, "push", *await self._push_target(repo), branch, url=repo["url"])
        pushed = rc == 0
        await self.db.set_github_repo_synced(slug, datetime.now(timezone.utc).isoformat())
        return {"ok": True, "slug": slug, "branch": branch, "pushed": pushed,
                "push_error": "" if pushed else (perr.strip() or "push failed (check the bot token's write access)")}

    async def push_and_open_pr(self, slug, branch, title, body, base=None) -> dict:
        """Push a local branch (e.g. improve/autopilot) to origin and open one PR from it. Used to send
        the autopilot's accumulated work to GitHub for review."""
        error = push_refspec_error(branch)
        if error:
            return {"ok": False, "error": error}
        repo = await self._require(slug)
        # A base the remote does not have cannot be a PR target, and GitHub's own answer to that
        # ("Base ref must be a branch") arrives only AFTER the head branch is pushed. `open_fix_pr`
        # already refuses it up front; a working line reaches this function too.
        if base:
            rc, out, _e = await self._git(repo["local_path"], "ls-remote", "--heads", "origin", base)
            if rc != 0 or not (out or "").strip():
                return {"ok": False, "error": (
                    f"'{base}' is not on the remote, so no PR can target it — push it "
                    f"(`git push -u origin {base}`), or clear the working line, and try again")}
        rc, _o, err = await self._git_auth(repo["local_path"], "push",
                                          *await self._push_target(repo), branch, url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or "git push failed (check write access)"}
        return await self.open_pr(slug, title, body, base=base, head=branch)

    async def _push_target(self, repo: dict) -> list[str]:
        """Where to push, and whether to set upstream.

        Glyph authenticates git through `http.extraheader`, which is an HTTPS mechanism: on an
        `origin` that is `git@github.com:...` it has no effect and the push falls through to
        whatever SSH key the server process happens to have. Granting the bot access on GitHub does
        not change that — it covers everything going through `gh`, which is every other operation
        here, but not this one.

        An ADOPTED repository is the user's own working copy, so rewriting its `origin` would change
        how they push for the rest of that repository's life. The HTTPS URL is named for this one
        invocation instead and the remote is left alone.

        `-u` is dropped in that case deliberately: an upstream set to a bare URL is not a tracking
        branch. A repo Glyph cloned keeps `-u origin` exactly as before."""
        rc, out, _ = await self._git(repo["local_path"], "remote", "get-url", "origin")
        if rc == 0 and out.strip().startswith("https://"):
            return ["-u", "origin"]
        return [str(repo.get("url") or "origin")]

    #: Branches Glyph creates for exactly one proposal and resets when that proposal is redone.
    _OWN_BRANCH_PREFIXES = ("improve/fix-", "initiative/")

    async def push(self, slug, branch=None) -> dict:
        repo = await self._require(slug)
        br = branch or await self._current_branch(repo["local_path"])
        error = push_refspec_error(br)
        if error:
            return {"ok": False, "error": error}
        rc, _out, err = await self._git_auth(repo["local_path"], "push",
                                             *await self._push_target(repo), br, url=repo["url"])
        if rc != 0:
            msg = err.strip()
            if "non-fast-forward" in msg or "rejected" in msg:
                # A fix branch carries one proposal, and redoing that proposal resets it —
                # dispatch's `branch -f` cuts it again from the current base, so the new commit is
                # not a descendant of the old. If the first attempt reached the remote (a PR that
                # failed to open, or one the user closed and asked for the fix again), the next push
                # is a real non-fast-forward and git refuses it: the shift then reported "Remote
                # moved" on work that had just passed the gate. Replacing it is what redoing the
                # proposal MEANS. `--force-with-lease`, not `--force`: if anything else moved that
                # branch, this still refuses.
                if br.startswith(self._OWN_BRANCH_PREFIXES):
                    # The lease has to name what we expect the remote to hold. A bare
                    # `--force-with-lease` compares against the remote-TRACKING ref, and Glyph
                    # pushes to a URL rather than to `origin` (see `_push_target`), so git never
                    # wrote one — it answers "stale info" and refuses, which made the retry inert on
                    # exactly the path that needed it. Read the remote's own sha and lease against
                    # that: a branch someone moved between the read and the push is still refused,
                    # which a plain `--force` would not be.
                    rc_ls, out_ls, _e = await self._git_auth(
                        repo["local_path"], "ls-remote", "--heads", "origin", br, url=repo["url"])
                    sha = (out_ls or "").split("\t")[0].strip() if rc_ls == 0 else ""
                    if sha:
                        rc2, _o2, err2 = await self._git_auth(
                            repo["local_path"], "push", f"--force-with-lease={br}:{sha}",
                            *await self._push_target(repo), br, url=repo["url"])
                        if rc2 == 0:
                            return {"ok": True, "slug": slug, "branch": br, "forced": True}
                        return {"ok": False, "error": (err2.strip() or msg)}
                return {"ok": False, "error": "Remote moved — run `github sync` first, then push."}
            return {"ok": False, "error": msg or "git push failed"}
        return {"ok": True, "slug": slug, "branch": br}

    async def update_local_branch(self, slug, branch) -> dict:
        """Fast-forward the LOCAL `branch` to origin's copy of it, without touching the checkout.

        `git fetch origin <b>:<b>` writes only the ref: it refuses a non-fast-forward (no `+`), and
        git itself refuses a branch that is checked out anywhere — so a working tree someone is
        standing in is never moved. Used after a PR merged on GitHub, so the local default branch
        holds what was just merged instead of lagging behind it until the next sync."""
        repo = await self._require(slug)
        rc, _out, err = await self._git_auth(repo["local_path"], "fetch", "origin",
                                             f"{branch}:{branch}", url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or "git fetch failed"}
        return {"ok": True, "slug": slug, "branch": branch}

    async def pr_merged_around(self, slug, branch=None) -> dict | None:
        """The open PR this push would merge AROUND, or None.

        A push of `src` to `dst` merges around PR #n when #n targets `dst`, `src` already contains
        #n's head commit (someone merged the PR branch locally), and the base on GitHub does not —
        so the push would land the PR's work while the PR itself stays open. `branch` may be a
        refspec (`+src:dst`), as `push` passes it straight to git.

        Fails OPEN: when GitHub cannot be asked, None — an ordinary push must keep working without
        `gh`, and without `gh` there is no merge_pr to point at either."""
        repo = await self._require(slug)
        lp = repo["local_path"]
        spec = (branch or "").lstrip("+") or await self._current_branch(lp)
        src, _, dst = spec.partition(":")
        if not dst and src == "HEAD":           # `git push origin HEAD`: the current branch
            dst = await self._current_branch(lp)
        dst = (dst or src).removeprefix("refs/heads/")
        if not src or not dst or not gh_available():
            return None
        rc, out, _err = await self._gh(lp, "pr", "list", "--base", dst, "--state", "open",
                                       "--json", "number,headRefName,headRefOid,baseRefName", url=repo["url"])
        if rc != 0:
            return None
        try:
            pulls = json.loads(out or "[]")
        except json.JSONDecodeError:
            return None
        for pr in pulls if isinstance(pulls, list) else []:
            oid = str((pr or {}).get("headRefOid") or "")
            if not oid:
                continue
            rc_l, _o, _e = await self._git(lp, "merge-base", "--is-ancestor", oid, src)
            if rc_l != 0:
                continue                    # this push does not carry the PR's head
            rc_r, _o, _e = await self._git(lp, "merge-base", "--is-ancestor", oid, f"origin/{dst}")
            if rc_r == 0:
                continue                    # GitHub's base already holds it — nothing is bypassed
            return {"number": pr.get("number"), "head": pr.get("headRefName"), "base": dst}
        return None

    async def open_pr(self, slug, title, body, base=None, head=None, labels=None) -> dict:
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "PR creation needs the `gh` CLI on the host."}
        args = ["pr", "create", "--title", _en_title(title, "Change proposed by Glyph"),
                "--body", _en(body) or "",
                "--base", base or repo["default_branch"]]
        if head:
            args += ["--head", head]
        for lbl in (labels or []):          # caller ensures them first — a missing label fails create
            args += ["--label", lbl]
        rc, out, err = await self._gh(repo["local_path"], *args, url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or "gh pr create failed"}
        return {"ok": True, "pr_url": out.strip()}

    #: `gh pr merge` strategies. A fixed map, not string interpolation: the value arrives from an HTTP
    #: request and ends up in an argv, so it is matched against this set or refused.
    MERGE_STRATEGIES = {"squash": "--squash", "merge": "--merge", "rebase": "--rebase"}

    async def merge_pr(self, slug, number, strategy="squash", delete_branch=True) -> dict:
        """Merge a PR. Squash by default — one fix, one commit on the default branch — and delete the
        fix branch, which has no further use once it is in.

        Deliberately NOT `--auto`: that hands the decision to GitHub Actions and merges later, out of
        sight. Glyph's gate already ran the suite and the build against this exact commit, locally,
        and local verification is the standard here — a merge from Glyph must not start depending on
        external CI to mean anything."""
        flag = self.MERGE_STRATEGIES.get(strategy)
        if not flag:
            return {"ok": False,
                    "error": f"unknown merge strategy '{strategy}' — "
                             f"use one of: {', '.join(sorted(self.MERGE_STRATEGIES))}"}
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "merging needs the `gh` CLI on the host."}
        args = ["pr", "merge", str(number), flag]
        if delete_branch:
            args.append("--delete-branch")
        rc, out, err = await self._gh(repo["local_path"], *args, url=repo["url"])
        if rc != 0:
            reason = err.strip() or "gh pr merge failed"
            return {"ok": False, "error": await self._why_unmergeable(repo, number, reason)}
        return {"ok": True, "slug": slug, "number": number, "strategy": strategy}

    async def _why_unmergeable(self, repo: dict, number, reason: str) -> str:
        """Turn "Pull request is not mergeable" into something the reader can act on.

        That sentence names neither the cause nor a remedy, and it is the one a conflicting PR
        always gets. GitHub knows the answer — ask it, and only when the merge has already failed,
        so the ordinary path pays nothing. A lookup that fails leaves the original reason alone:
        a worse explanation must never replace the real one."""
        try:
            rc, out, _err = await self._gh(
                repo["local_path"], "pr", "view", str(number),
                "--json", "mergeable,mergeStateStatus,baseRefName,headRefName", url=repo["url"])
            info = json.loads(out) if rc == 0 and out.strip() else {}
        except (json.JSONDecodeError, OSError, ValueError):
            return reason
        base, head = info.get("baseRefName") or "", info.get("headRefName") or ""
        state = (info.get("mergeable") or "").upper()
        if state == "CONFLICTING":
            return (f"{reason} — it conflicts with '{base}'. Bring '{head}' up to date with "
                    f"'{base}' and push it again, or drop this fix and let it be redone from the "
                    f"current '{base}'.")
        if state == "UNKNOWN":
            return (f"{reason} — GitHub has not finished working out whether it merges. "
                    f"Try again in a moment.")
        blocked = (info.get("mergeStateStatus") or "").upper()
        if blocked and blocked not in ("CLEAN", "UNSTABLE", "HAS_HOOKS"):
            return f"{reason} — GitHub reports the PR as {blocked.lower()} against '{base}'."
        return reason

    async def pr_state(self, slug, number) -> dict:
        """`{ok, state, merged}` for ONE pull request — OPEN / CLOSED / MERGED.

        Needed because a card's `pr_open` says what was true when the PR was opened, and the PR can
        be closed or merged on GitHub afterwards without Glyph hearing about it. Anything deciding
        what a card may still do has to ask the PR, not the status."""
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "needs the `gh` CLI on the host."}
        rc, out, err = await self._gh(repo["local_path"], "pr", "view", str(number),
                                      "--json", "state,mergedAt", url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or f"could not read PR #{number}"}
        try:
            info = json.loads(out) if out.strip() else {}
        except json.JSONDecodeError:
            return {"ok": False, "error": f"could not read PR #{number}"}
        return {"ok": True, "state": (info.get("state") or "").upper(),
                "merged": bool(info.get("mergedAt"))}

    async def pr_status(self, slug) -> dict:
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "needs the `gh` CLI on the host."}
        if (await self.auth.token_for(repo["url"])).startswith("ghs_"):     # an installation token
            return {"ok": False, "error": "pr status needs a user account; use pr view"}
        rc, out, err = await self._gh(repo["local_path"], "pr", "status", url=repo["url"])
        return {"ok": rc == 0, "detail": out.strip() if rc == 0 else (err.strip() or "no PR")}

    # --- issues (via the gh CLI, same auth as open_pr) ---
    async def list_issues(self, slug, state="open") -> dict:
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "needs the `gh` CLI on the host."}
        rc, out, err = await self._gh(repo["local_path"], "issue", "list",
                                      "--state", state, "--json", "number,title,state,labels,updatedAt", url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or "gh issue list failed"}
        import json as _json
        return {"ok": True, "slug": slug, "issues": _json.loads(out or "[]")}

    async def read_issue(self, slug, number) -> dict:
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "needs the `gh` CLI on the host."}
        rc, out, err = await self._gh(repo["local_path"], "issue", "view", str(number),
                                      "--comments", "--json", "number,title,body,state,labels,comments", url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or "gh issue view failed"}
        import json as _json
        return {"ok": True, "slug": slug, "issue": _json.loads(out or "{}")}

    async def comment_issue(self, slug, number, body) -> dict:
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "needs the `gh` CLI on the host."}
        rc, out, err = await self._gh(repo["local_path"], "issue", "comment", str(number),
                                      "--body", _en(body) or "", url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or "gh issue comment failed"}
        return {"ok": True, "slug": slug, "number": number, "comment_url": out.strip()}

    async def create_issue(self, slug, title, body, labels=None) -> dict:
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "needs the `gh` CLI on the host."}
        args = ["issue", "create", "--title", _en_title(title, "Issue filed by Glyph"),
                "--body", _en(body) or ""]
        for lbl in (labels or []):
            args += ["--label", lbl]
        rc, out, err = await self._gh(repo["local_path"], *args, url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or "gh issue create failed"}
        return {"ok": True, "slug": slug, "issue_url": out.strip()}

    async def is_public(self, slug) -> bool | None:
        """Whether the repo is visible to the world. True/False, or None when it can't be determined —
        callers must treat None as PUBLIC, because the cost of guessing wrong is disclosing a
        vulnerability."""
        repo = await self._require(slug)
        if not gh_available():
            return None
        rc, out, err = await self._gh(repo["local_path"], "repo", "view", "--json", "isPrivate", url=repo["url"])
        if rc != 0:
            return None
        import json as _json
        try:
            return not bool(_json.loads(out or "{}").get("isPrivate"))
        except (ValueError, AttributeError):
            return None

    async def close_issue(self, slug, number, comment=None, reason=None) -> dict:
        """`reason` is gh's own value ("completed" / "not planned"); None leaves it to GitHub."""
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "needs the `gh` CLI on the host."}
        args = ["issue", "close", str(number)]
        if reason:
            args += ["--reason", reason]
        if comment:
            args += ["--comment", _en(comment)]
        rc, out, err = await self._gh(repo["local_path"], *args, url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or "gh issue close failed"}
        return {"ok": True, "slug": slug, "number": number}

    async def reopen_issue(self, slug, number, comment=None) -> dict:
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "needs the `gh` CLI on the host."}
        args = ["issue", "reopen", str(number)]
        if comment:
            args += ["--comment", _en(comment)]
        rc, _out, err = await self._gh(repo["local_path"], *args, url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or "gh issue reopen failed"}
        return {"ok": True, "slug": slug, "number": number}

    async def issue_state(self, slug, number) -> dict:
        """`{ok, state, state_reason}` for one issue as GitHub reports it NOW (OPEN / CLOSED)."""
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "needs the `gh` CLI on the host."}
        rc, out, err = await self._gh(repo["local_path"], "issue", "view", str(number),
                                      "--json", "state,stateReason", url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or f"could not read issue #{number}"}
        try:
            info = json.loads(out) if out.strip() else {}
        except json.JSONDecodeError:
            return {"ok": False, "error": f"could not read issue #{number}"}
        return {"ok": True, "state": str(info.get("state") or "").upper(),
                "state_reason": info.get("stateReason")}

    #: What a merge decision reads off a PR — its state, whether GitHub thinks it merges, what it
    #: merges into, and the checks (reported, never waited on).
    _PR_MERGE_FIELDS = ("number,state,isDraft,mergeable,mergeStateStatus,baseRefName,headRefName,"
                        "headRefOid,mergedAt,mergeCommit,statusCheckRollup")

    async def pr_merge_facts(self, slug, number) -> dict:
        """`{ok, pr}` — the PR as GitHub reports it now, with everything a merge decision needs."""
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "needs the `gh` CLI on the host."}
        rc, out, err = await self._gh(repo["local_path"], "pr", "view", str(number),
                                      "--json", self._PR_MERGE_FIELDS, url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or f"could not read PR #{number}"}
        try:
            pr = json.loads(out) if out.strip() else {}
        except json.JSONDecodeError:
            return {"ok": False, "error": f"could not read PR #{number}"}
        return {"ok": True, "pr": pr}

    async def merge_settings(self, slug) -> dict | None:
        """The repo's allow_* merge settings, or None when GitHub would not say."""
        repo = await self._require(slug)
        if not gh_available():
            return None
        rc, out, _err = await self._gh(repo["local_path"], "repo", "view", "--json",
                                       "mergeCommitAllowed,squashMergeAllowed,rebaseMergeAllowed", url=repo["url"])
        if rc != 0:
            return None
        try:
            info = json.loads(out) if out.strip() else None
        except json.JSONDecodeError:
            return None
        return info if isinstance(info, dict) else None

    async def ensure_label(self, slug, name, color="ededed", description="") -> dict:
        """Create (or update) a label so a later --add-label can't fail on a repo that never had it.
        `--force` makes it idempotent."""
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "needs the `gh` CLI on the host."}
        rc, out, err = await self._gh(repo["local_path"], "label", "create", name,
                                      "--color", color, "--description", description or "", "--force", url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or "gh label create failed"}
        return {"ok": True, "slug": slug, "label": name}

    async def label_issue(self, slug, number, add=None, remove=None) -> dict:
        """Add/remove labels on an issue. Labels in `add` are ensured first (a missing label makes
        `gh issue edit --add-label` fail), and removing a label the issue doesn't carry is not an error."""
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "needs the `gh` CLI on the host."}
        args = ["issue", "edit", str(number)]
        for lbl in (add or []):
            await self.ensure_label(slug, lbl)
            args += ["--add-label", lbl]
        for lbl in (remove or []):
            args += ["--remove-label", lbl]
        if len(args) == 3:                        # nothing to change
            return {"ok": True, "slug": slug, "number": number}
        rc, out, err = await self._gh(repo["local_path"], *args, url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or "gh issue edit failed"}
        return {"ok": True, "slug": slug, "number": number}

    # --- pull requests (review surface) ---
    async def list_prs(self, slug, state="open") -> dict:
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "needs the `gh` CLI on the host."}
        rc, out, err = await self._gh(repo["local_path"], "pr", "list",
                                      "--state", state, "--json", "number,title,state,author,updatedAt", url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or "gh pr list failed"}
        import json as _json
        return {"ok": True, "slug": slug, "pulls": _json.loads(out or "[]")}

    async def find_pr_for_branch(self, slug, branch) -> dict:
        """Whether an OPEN pull request already exists for `branch` — so a delivery status can say
        so up front instead of the caller finding out only when `open_pr` fails with 'a pull
        request for branch X already exists'."""
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "needs the `gh` CLI on the host."}
        rc, out, err = await self._gh(repo["local_path"], "pr", "list", "--head", branch,
                                      "--state", "open", "--json", "number,url,state", url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or "gh pr list failed"}
        import json as _json
        return {"ok": True, "slug": slug, "pulls": _json.loads(out or "[]")}

    async def read_pr(self, slug, number) -> dict:
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "needs the `gh` CLI on the host."}
        rc, out, err = await self._gh(repo["local_path"], "pr", "view", str(number),
                                      "--json", "number,title,body,state,comments", url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or "gh pr view failed"}
        import json as _json
        pr = _json.loads(out or "{}")
        rc2, diff, _ = await self._gh(repo["local_path"], "pr", "diff", str(number), url=repo["url"])
        if rc2 == 0:
            pr["diff"] = diff
        return {"ok": True, "slug": slug, "pr": pr}

    async def comment_pr(self, slug, number, body) -> dict:
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "needs the `gh` CLI on the host."}
        rc, out, err = await self._gh(repo["local_path"], "pr", "comment", str(number),
                                      "--body", _en(body) or "", url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or "gh pr comment failed"}
        return {"ok": True, "slug": slug, "number": number, "comment_url": out.strip()}

    _REVIEW_FLAG = {"approve": "--approve", "request_changes": "--request-changes", "comment": "--comment"}

    async def review_pr(self, slug, number, event, body="") -> dict:
        repo = await self._require(slug)
        if not gh_available():
            return {"ok": False, "error": "needs the `gh` CLI on the host."}
        flag = self._REVIEW_FLAG.get(event)
        if not flag:
            return {"ok": False, "error": f"bad review event: {event}"}
        args = ["pr", "review", str(number), flag]
        if body:
            args += ["--body", _en(body)]
        rc, _out, err = await self._gh(repo["local_path"], *args, url=repo["url"])
        if rc != 0:
            return {"ok": False, "error": err.strip() or "gh pr review failed"}
        return {"ok": True, "slug": slug, "number": number, "event": event}

    # ---- REST calls for the issue desk (github/desk.py) ------------------------------------
    # `gh api` with fields as -f/-F arguments: the runner has no stdin, and every body here is small
    # (a comment, a ref, one base64 image). Each answers {ok: False, error} instead of raising.
    async def _gh_api(self, slug: str, method: str, path: str, *, fields: dict | None = None,
                      paginate: bool = False, list_fields: dict | None = None) -> tuple[bool, object, str]:
        repo = await self._require(slug)
        if not gh_available():
            return False, None, "needs the `gh` CLI on the host."
        owner, name, _ = parse_repo_url(repo["url"])
        args = ["api", "-X", method, f"repos/{owner}/{name}/{path}" if path else f"repos/{owner}/{name}"]
        if paginate:
            args += ["--paginate", "--slurp"]
        for k, v in (fields or {}).items():
            args += ["-f", f"{k}={v}"]
        for k, values in (list_fields or {}).items():     # `labels[]=a -f labels[]=b` → an array
            for v in values:
                args += ["-f", f"{k}={v}"]
        rc, out, err = await self._gh(None, *args, url=repo["url"])
        if rc != 0:
            return False, None, (err.strip() or f"gh api {method} {path} failed")
        try:
            data = json.loads(out) if out.strip() else None
        except ValueError:
            return False, None, f"gh api {method} {path}: unreadable answer"
        if paginate and isinstance(data, list):
            data = [x for page in data for x in (page if isinstance(page, list) else [page])]
        return True, data, ""

    @staticmethod
    def _issue_shape(i: dict) -> dict:
        return {"number": i.get("number"), "title": i.get("title") or "", "body": i.get("body") or "",
                "state": i.get("state") or "", "author": (i.get("user") or {}).get("login") or "",
                "author_association": i.get("author_association") or "",
                "labels": [lb.get("name") for lb in i.get("labels") or [] if lb.get("name")],
                "created_at": i.get("created_at") or ""}

    async def issue_rest(self, slug, number) -> dict:
        ok, data, err = await self._gh_api(slug, "GET", f"issues/{int(number)}")
        if not ok or not isinstance(data, dict):
            return {"ok": False, "error": err or "no such issue"}
        return {"ok": True, **self._issue_shape(data)}

    async def pr_facts_rest(self, slug, number) -> dict:
        """When one pull request was merged ("" when it was not) and how many lines it changed."""
        ok, data, err = await self._gh_api(slug, "GET", f"pulls/{int(number)}")
        if not ok or not isinstance(data, dict):
            return {"ok": False, "error": err or "no such pull request"}
        return {"ok": True, "merged_at": data.get("merged_at") or "", "additions": data.get("additions"),
                "deletions": data.get("deletions")}

    async def list_open_issues_rest(self, slug) -> dict:
        ok, data, err = await self._gh_api(slug, "GET", "issues?state=open&per_page=100", paginate=True)
        if not ok:
            return {"ok": False, "error": err}
        # The issues endpoint lists pull requests too; the desk handles issues only.
        return {"ok": True, "issues": [self._issue_shape(i) for i in data or [] if "pull_request" not in i]}

    async def list_recent_closed_issues_rest(self, slug, limit: int = 30) -> dict:
        ok, data, err = await self._gh_api(
            slug, "GET", f"issues?state=closed&sort=updated&direction=desc&per_page={int(limit)}", paginate=False)
        if not ok:
            return {"ok": False, "error": err}
        return {"ok": True, "issues": [self._issue_shape(i) for i in data or [] if "pull_request" not in i]}

    async def issue_comments(self, slug, number) -> dict:
        ok, data, err = await self._gh_api(slug, "GET", f"issues/{int(number)}/comments?per_page=100",
                                           paginate=True)
        if not ok:
            return {"ok": False, "error": err}
        return {"ok": True, "comments": [
            {"id": int(c.get("id")), "author": (c.get("user") or {}).get("login") or "",
             "author_association": c.get("author_association") or "", "body": c.get("body") or "",
             "created_at": c.get("created_at") or ""} for c in data or []]}

    async def post_comment(self, slug, number, body) -> dict:
        ok, data, err = await self._gh_api(slug, "POST", f"issues/{int(number)}/comments",
                                           fields={"body": _en(body) or ""})
        if not ok or not isinstance(data, dict):
            return {"ok": False, "error": err or "the comment was not created"}
        return {"ok": True, "id": int(data.get("id")), "url": data.get("html_url") or ""}

    async def delete_comment(self, slug, comment_id: int) -> dict:
        ok, _data, err = await self._gh_api(slug, "DELETE", f"issues/comments/{int(comment_id)}")
        return {"ok": True} if ok else {"ok": False, "error": err}

    async def list_branches(self, slug) -> dict:
        ok, data, err = await self._gh_api(slug, "GET", "branches?per_page=100", paginate=True)
        if not ok:
            return {"ok": False, "error": err}
        return {"ok": True, "branches": [b.get("name") for b in data or [] if b.get("name")]}

    async def ensure_branch(self, slug, branch, from_branch) -> dict:
        ok, _data, _err = await self._gh_api(slug, "GET", f"git/ref/heads/{branch}")
        if ok:
            return {"ok": True, "created": False}
        ok, base, err = await self._gh_api(slug, "GET", f"git/ref/heads/{from_branch}")
        sha = ((base or {}).get("object") or {}).get("sha") if ok and isinstance(base, dict) else None
        if not sha:
            return {"ok": False, "error": err or f"no branch {from_branch!r} to start from"}
        ok, _data, err = await self._gh_api(slug, "POST", "git/refs",
                                            fields={"ref": f"refs/heads/{branch}", "sha": sha})
        return {"ok": True, "created": True} if ok else {"ok": False, "error": err}

    async def put_file(self, slug, branch, path, content: bytes, message) -> dict:
        repo = await self._require(slug)
        owner, name, _ = parse_repo_url(repo["url"])
        ok, _data, err = await self._gh_api(
            slug, "PUT", f"contents/{path}",
            fields={"message": _en(message) or "evidence", "branch": branch,
                    "content": base64.b64encode(content).decode()})
        if not ok:
            return {"ok": False, "error": err}
        return {"ok": True, "url": f"https://github.com/{owner}/{name}/blob/{branch}/{path}?raw=true"}

    # ---- steps 3–5 of the issue desk: who may say go, refs, PRs without a checkout, issues ----
    async def permission(self, slug, login) -> dict:
        """What GitHub says `login` may do in this repository — not `author_association`, which says
        MEMBER for an org member with read access only."""
        ok, data, err = await self._gh_api(slug, "GET", f"collaborators/{login}/permission")
        if not ok or not isinstance(data, dict):
            return {"ok": False, "error": err or "no permission answer"}
        return {"ok": True, "permission": (data.get("role_name") or data.get("permission") or "none").lower()}

    async def create_ref(self, slug, ref, sha) -> dict:
        """Create `ref` at `sha` — atomic on GitHub: it fails when the ref already exists."""
        ok, _data, err = await self._gh_api(slug, "POST", "git/refs", fields={"ref": ref, "sha": sha})
        if ok:
            return {"ok": True}
        return {"ok": False, "exists": "already exists" in (err or "").lower(), "error": err}

    async def get_ref(self, slug, ref) -> dict:
        """`{ok, sha, date}` — `date` is the commit's committer time, so a lock's age can be read."""
        name = ref[len("refs/"):] if ref.startswith("refs/") else ref
        ok, data, err = await self._gh_api(slug, "GET", f"git/ref/{name}")
        sha = ((data or {}).get("object") or {}).get("sha") if ok and isinstance(data, dict) else None
        if not sha:
            return {"ok": False, "error": err or f"no ref {ref}"}
        date = None
        ok, commit, _err = await self._gh_api(slug, "GET", f"git/commits/{sha}")
        if ok and isinstance(commit, dict):
            from datetime import datetime
            raw = ((commit.get("committer") or {}).get("date") or "").replace("Z", "+00:00")
            try:
                date = datetime.fromisoformat(raw).timestamp() if raw else None
            except ValueError:
                date = None
        return {"ok": True, "sha": sha, "date": date}

    async def repo_default_branch(self, slug) -> dict:
        """The default branch as GitHub says it now — never the locally detected guess."""
        ok, data, err = await self._gh_api(slug, "GET", "")
        name = (data or {}).get("default_branch") if ok and isinstance(data, dict) else None
        return {"ok": True, "default_branch": name} if name else {"ok": False, "error": err or "no default branch"}

    async def lock_commit(self, slug, message) -> dict:
        """A fresh commit (the default branch's tree, its head as parent) for a lock ref to point at —
        its committer date is when the lock was taken, so a stale lock can be told from a held one."""
        repo = await self._require(slug)
        ok, ref, err = await self._gh_api(slug, "GET", f"git/ref/heads/{repo['default_branch']}")
        head = ((ref or {}).get("object") or {}).get("sha") if ok and isinstance(ref, dict) else None
        if not head:
            return {"ok": False, "error": err or "no default branch head"}
        ok, commit, err = await self._gh_api(slug, "GET", f"git/commits/{head}")
        tree = ((commit or {}).get("tree") or {}).get("sha") if ok and isinstance(commit, dict) else None
        if not tree:
            return {"ok": False, "error": err or "no tree"}
        ok, made, err = await self._gh_api(slug, "POST", "git/commits", fields={"message": message, "tree": tree},
                                           list_fields={"parents[]": [head]})
        if not ok or not isinstance(made, dict) or not made.get("sha"):
            return {"ok": False, "error": err or "the lock commit was not made"}
        return {"ok": True, "sha": made["sha"]}

    async def delete_ref(self, slug, ref) -> dict:
        name = ref[len("refs/"):] if ref.startswith("refs/") else ref
        ok, _data, err = await self._gh_api(slug, "DELETE", f"git/refs/{name}")
        return {"ok": True} if ok else {"ok": False, "error": err}

    async def pr_for(self, slug, head, base) -> dict:
        """The open PR from `head` into `base`: `{ok, number|None, body}`."""
        repo = await self._require(slug)
        owner, _name, _ = parse_repo_url(repo["url"])
        ok, data, err = await self._gh_api(slug, "GET", f"pulls?state=open&head={owner}:{head}&base={base}")
        if not ok:
            return {"ok": False, "error": err}
        first = (data or [None])[0] if isinstance(data, list) else None
        return {"ok": True, "number": int(first["number"]) if first else None,
                "body": (first or {}).get("body") or ""}

    async def update_pr_body(self, slug, number, body) -> dict:
        ok, _data, err = await self._gh_api(slug, "PATCH", f"pulls/{int(number)}", fields={"body": _en(body) or ""})
        return {"ok": True} if ok else {"ok": False, "error": err}

    async def create_pr_rest(self, slug, *, head, base, title, body) -> dict:
        ok, data, err = await self._gh_api(slug, "POST", "pulls", fields={
            "head": head, "base": base, "title": _en_title(title, "Change proposed by Glyph"),
            "body": _en(body) or ""})
        if not ok or not isinstance(data, dict) or not data.get("number"):
            return {"ok": False, "error": err or "the PR was not created"}
        return {"ok": True, "number": int(data["number"]), "url": data.get("html_url") or ""}

    async def merge_pr_rest(self, slug, number, *, title) -> dict:
        """Squash-merge a PR (no `--auto`: see `merge_pr`), then delete its head branch, best-effort."""
        ok, pr, _err = await self._gh_api(slug, "GET", f"pulls/{int(number)}")
        head = ((pr or {}).get("head") or {}).get("ref") if ok and isinstance(pr, dict) else ""
        ok, data, err = await self._gh_api(slug, "PUT", f"pulls/{int(number)}/merge", fields={
            "merge_method": "squash", "commit_title": _en_title(title, f"Merge #{number}")})
        if not ok or not isinstance(data, dict) or not data.get("sha"):
            return {"ok": False, "error": err or "the PR was not merged"}
        if head:
            try:
                await self.delete_ref(slug, f"refs/heads/{head}")
            except Exception:                         # noqa: BLE001 — the merge happened; cleanup is extra
                pass
        return {"ok": True, "sha": data["sha"]}

    async def compare(self, slug, base, head) -> dict:
        ok, data, err = await self._gh_api(slug, "GET", f"compare/{base}...{head}")
        if not ok or not isinstance(data, dict):
            return {"ok": False, "error": err or "no comparison"}
        return {"ok": True, "ahead_by": int(data.get("ahead_by") or 0),
                "commits": [{"sha": c.get("sha") or "", "message": (c.get("commit") or {}).get("message") or ""}
                            for c in data.get("commits") or []]}

    async def create_issue_rest(self, slug, title, body, labels=None) -> dict:
        fields = {"title": _en_title(title, "Found by Glyph"), "body": _en(body) or ""}
        ok, data, err = await self._gh_api(slug, "POST", "issues", fields=fields,
                                           list_fields={"labels[]": list(labels or [])})
        if not ok or not isinstance(data, dict) or not data.get("number"):
            return {"ok": False, "error": err or "the issue was not created"}
        return {"ok": True, "number": int(data["number"])}

    async def close_issue_rest(self, slug, number, comment) -> dict:
        if comment:
            posted = await self.post_comment(slug, number, comment)
            if not posted.get("ok"):
                return posted
        ok, _data, err = await self._gh_api(slug, "PATCH", f"issues/{int(number)}", fields={"state": "closed"})
        return {"ok": True} if ok else {"ok": False, "error": err}

    async def whoami(self) -> str | None:
        got = await self.identity()
        return got[0] if got else None

    async def identity(self, *, raise_rejected: bool = False) -> tuple[str, int] | None:
        """The PAT account's (login, id), or None when gh, the token or the network is missing.
        The id is what GitHub links a noreply address by, so a commit can name the account.
        `raise_rejected`: GitHub refusing the token raises `AppError("rejected")` instead of None,
        so a caller can tell a dead token from an offline machine."""
        pat = self.auth.pat()
        if not gh_available() or not pat:
            return None
        rc, out, err = await self._run("gh", ["api", "user", "--jq", '"\\(.login) \\(.id)"'], None,
                                       {"GH_TOKEN": pat})
        if raise_rejected and rc != 0 and ("HTTP 401" in err or "Bad credentials" in err):
            from glyph.github.app_auth import AppError
            raise AppError("rejected", "HTTP 401")
        parts = out.split()
        if rc != 0 or len(parts) != 2 or not parts[1].isdigit():
            return None
        return parts[0], int(parts[1])
