"""One release PR per repository (steps 3–5 design §8): from the branch Glyph works on into the default
branch, opened when that branch is ahead and none is open, its body rewritten by code after every Glyph
merge. Glyph never merges it — beta → production is a person's decision. No code path here merges."""
from __future__ import annotations

import re

#: The squash title Glyph gives every fix it merges (desk_test.TestStage.merge).
_FIX_TITLE = re.compile(r"^Fix #(?P<issue>\d+): (?P<title>.*?) \(#(?P<pr>\d+)\)\s*$")


def render_release(branch: str, default: str, fixes: list[tuple[int, str, int]], other: int) -> str:
    out = [f"This brings `{branch}` into `{default}`. Glyph keeps this description up to date after every "
           "fix it merges, and never merges this PR itself — a person decides when it reaches production."]
    if fixes:
        out.append("### Fixed by Glyph\n" + "\n".join(f"- #{i} {t} (#{p})" for i, t, p in fixes))
    if other:
        out.append(f"and {other} other commit(s).")
    return "\n\n".join(out)


async def refresh(mgr, repo: dict, *, db=None) -> None:
    slug = repo["slug"]
    got = await mgr.repo_default_branch(slug)
    branch, default = repo.get("desk_branch") or "", (got.get("default_branch") if got.get("ok") else "") or ""
    if not branch or not default or branch == default:
        return
    cmp = await mgr.compare(slug, default, branch)
    if not cmp.get("ok") or not cmp.get("ahead_by"):
        return
    fixes, other = [], 0
    for c in cmp.get("commits") or []:
        m = _FIX_TITLE.match((c.get("message") or "").splitlines()[0] if c.get("message") else "")
        if m:
            fixes.append((int(m["issue"]), m["title"], int(m["pr"])))
        else:
            other += 1
    body = render_release(branch, default, fixes, other)
    existing = await mgr.pr_for(slug, branch, default)
    if existing.get("ok") and existing.get("number"):
        if (existing.get("body") or "") != body:
            await mgr.update_pr_body(slug, existing["number"], body)
        return
    await mgr.create_pr_rest(slug, head=branch, base=default, title=f"Release: {branch} → {default}", body=body)
