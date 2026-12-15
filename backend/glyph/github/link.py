"""Link a project's parts to the GitHub repositories they already are.

A part is one repository of a multi-repo solution, and the folder on disk usually knows its own
remote. So nothing here is typed or guessed: each part's `origin` is read, and the repository is
registered pointing at THAT folder rather than a fresh clone. The user works in one copy, and so
does Glyph.

Registration is local — reading a remote and an existing ref touches no network and publishes
nothing — so this is safe to run without asking. Everything it enables (issues, pull requests,
comments) stays behind the same approval gates it always had."""
from __future__ import annotations


async def link_project_parts(db, manager, project_id: str) -> dict:
    """Adopt every part of `project_id` that has a GitHub remote and is not already linked.

    Returns `{"linked": {part_name: slug}, "already": [...], "no_remote": [...], "missing": [...]}`.
    A part with no GitHub side lands in `no_remote` and is not an error: on a real solution one part
    is a site nobody has pushed anywhere. Reporting each part is the point — the caller shows which
    ones got linked instead of leaving the user to infer it from silence."""
    out: dict = {"linked": {}, "already": [], "no_remote": [], "missing": []}
    for part in await db.list_parts(project_id):
        name = str(part.get("name") or "")
        root = str(part.get("root_dir") or "")
        if str(part.get("repo_slug") or ""):
            out["already"].append(name)
            continue
        if not root or not await _is_dir(root):
            out["missing"].append(name)
            continue
        row = await manager.adopt_local(root, project_id=project_id)
        if not row:
            out["no_remote"].append(name)
            continue
        await db.set_part_repo_slug(part["id"], row["slug"])
        out["linked"][name] = row["slug"]
    return out


async def _is_dir(path: str) -> bool:
    import asyncio
    import os
    return await asyncio.to_thread(os.path.isdir, path)
