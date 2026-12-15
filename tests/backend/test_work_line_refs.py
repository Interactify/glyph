"""Everything that names a branch to the outside world names the working line.

A permalink, a PR base and GitHub's own `Closes #N` all used the repository's default branch,
because until a project could nominate a line that WAS the branch its work lived on. With a line
set, the scan reads the line's tree, the fix is cut from it and its PR targets it — so a link built
against the default branch points at a file that may not be there, and `Closes #N` silently does
nothing, because GitHub only honours it for a PR merged into the default branch.
"""
import pytest

from glyph.improve.issues import code_link, format_issue, format_pr


PROP = {"id": "p1", "category": "dependencies", "title": "[npm-audit] lodash",
        "rationale": "r", "planned_change": "c", "tier": "verifiable",
        "source": {"tool": "npm-audit", "rule_id": "lodash", "file": "src/a.ts", "line": 12,
                   "issue_number": 12}}


def test_a_permalink_points_into_the_branch_the_finding_was_read_from():
    link = code_link("src/a.ts", 12, "https://github.com/o/r", "beta")
    assert "/blob/beta/src/a.ts#L12" in link


def test_an_issue_links_into_the_working_line():
    _title, body = format_issue(PROP, repo_url="https://github.com/o/r", ref="beta")
    assert "/blob/beta/src/a.ts#L12" in body


def test_a_pr_links_into_the_working_line():
    _title, body = format_pr(PROP, repo_url="https://github.com/o/r", ref="beta")
    assert "/blob/beta/src/a.ts#L12" in body


# GitHub closes an issue from `Closes #N` ONLY when the PR merges into the repository's default
# branch. Merging into a release line does nothing at all — so the issue the shift filed, labelled
# `glyph:in-progress` and leased, would stay open for every fix the loop ever shipped to the line.

async def test_shipping_into_the_line_closes_the_issue_itself(monkeypatch, tmp_path):
    from glyph.improve import ship
    closed = []

    class RM:
        async def merge_pr(self, slug, number, strategy="squash", delete_branch=True):
            return {"ok": True}

        async def sync(self, slug):
            return {"ok": True}

        async def close_issue(self, slug, number, comment=""):
            closed.append((slug, number, comment))
            return {"ok": True}

    async def fake_open(repo_manager, repo, proposal, *, run_command, base_branch=""):
        return {"ok": True, "pr_url": "https://github.com/o/r/pull/7"}
    monkeypatch.setattr("glyph.improve.pr.open_fix_pr", fake_open)

    async def noop(*a, **k):
        return ""
    repo = {"slug": "o__r", "local_path": str(tmp_path), "url": "https://github.com/o/r",
            "default_branch": "main", "autonomy_level": "auto"}
    prop = {"id": "p1", "status": "delivered", "title": "t",
            "source": {"orig_branch": "beta", "fix_branch": "improve/fix-p1", "issue_number": 12}}

    res = await ship.ship_fix(RM(), repo, prop, run_command=noop, base_branch="beta")
    assert res["ok"] is True
    assert closed == [("o__r", 12, closed[0][2])], "the issue must be closed explicitly"
    assert "beta" in closed[0][2]


async def test_shipping_into_the_default_branch_leaves_closing_to_github(monkeypatch, tmp_path):
    """`Closes #N` in the PR body already does it — closing again would post a needless comment."""
    from glyph.improve import ship
    closed = []

    class RM:
        async def merge_pr(self, slug, number, strategy="squash", delete_branch=True):
            return {"ok": True}

        async def sync(self, slug):
            return {"ok": True}

        async def close_issue(self, slug, number, comment=""):
            closed.append(number)
            return {"ok": True}

    async def fake_open(repo_manager, repo, proposal, *, run_command, base_branch=""):
        return {"ok": True, "pr_url": "https://github.com/o/r/pull/7"}
    monkeypatch.setattr("glyph.improve.pr.open_fix_pr", fake_open)

    async def noop(*a, **k):
        return ""
    repo = {"slug": "o__r", "local_path": str(tmp_path), "url": "https://github.com/o/r",
            "default_branch": "main", "autonomy_level": "auto"}
    prop = {"id": "p1", "status": "delivered", "title": "t",
            "source": {"orig_branch": "main", "fix_branch": "improve/fix-p1", "issue_number": 12}}

    await ship.ship_fix(RM(), repo, prop, run_command=noop, base_branch="")
    assert closed == []
