"""Regression coverage for adopting each part's existing repository."""

from glyph.github.link import link_project_parts
from glyph.github.manager import RepoManager


class _LocalGit:
    """Allow only the local Git reads used by adoption; anything else is a test failure."""

    def __init__(self, remotes):
        self.remotes = remotes
        self.calls = []

    async def __call__(self, program, args, cwd, env):
        args = list(args)
        self.calls.append((program, args, cwd, dict(env or {})))
        if program != "git":
            raise AssertionError(f"linking attempted a non-Git command: {program} {args}")
        if args[:3] == ["remote", "get-url", "origin"]:
            return self.remotes.get(cwd, (1, "", "fatal: No such remote 'origin'"))
        if args[:1] == ["symbolic-ref"]:
            return (0, "refs/remotes/origin/main\n", "")
        if args[:1] == ["branch"]:
            return (0, "", "")
        raise AssertionError(f"linking attempted a non-local or unexpected Git command: {args}")


def _manager(db, tmp_path, remotes):
    runner = _LocalGit(remotes)
    manager = RepoManager(
        db, token_getter=lambda: "must-not-be-used",
        workspace=str(tmp_path / "glyph-workspace"), runner=runner)
    return manager, runner


async def test_link_route_reads_each_parts_remote_and_reports_outcomes(db, tmp_path, monkeypatch):
    await db.create_project("p1", "Acme", root_dir="")
    roots = {}
    for name in ("api", "web", "already", "site"):
        roots[name] = tmp_path / name
        roots[name].mkdir()
    for name, root in roots.items():
        await db.create_part("p1", name, str(root),
                             repo_slug="acme__already" if name == "already" else None)
    # Make the pre-linked part a real registration, rather than a stale slug.
    await db.add_github_repo("acme__already", "https://github.com/acme/already",
                             str(roots["already"]), "main", project_id="p1")

    remotes = {
        str(roots["api"]): (0, "git@github.com:acme/api.git\n", ""),
        str(roots["web"]): (0, "https://github.com/acme/web.git\n", ""),
        str(roots["site"]): (1, "", "fatal: No such remote 'origin'"),
    }
    manager, runner = _manager(db, tmp_path, remotes)
    from glyph import server
    monkeypatch.setattr(server.app.state, "db", db, raising=False)
    monkeypatch.setattr(server, "_repo_manager", lambda: manager)

    result = await server.link_part_repos("p1")

    assert result == {
        "ok": True,
        "linked": {"api": "acme__api", "web": "acme__web"},
        "already": ["already"],
        "no_remote": ["site"],
        "missing": [],
    }
    remote_calls = [call for call in runner.calls
                    if call[1][:3] == ["remote", "get-url", "origin"]]
    assert [call[2] for call in remote_calls] == [
        str(roots["api"]), str(roots["web"]), str(roots["site"])]
    by_name = {part["name"]: part for part in await db.list_parts("p1")}
    assert by_name["api"]["repo_slug"] == "acme__api"
    assert by_name["web"]["repo_slug"] == "acme__web"
    assert by_name["already"]["repo_slug"] == "acme__already"
    assert not by_name["site"]["repo_slug"]
    for name, slug in (("api", "acme__api"), ("web", "acme__web")):
        row = await db.get_github_repo(slug)
        assert row["local_path"] == str(roots[name])
        assert row["project_id"] == "p1"


async def test_link_reports_blank_and_nonexistent_roots_as_missing(db, tmp_path):
    await db.create_project("p1", "Acme", root_dir="")
    await db.create_part("p1", "blank", "")
    await db.create_part("p1", "gone", str(tmp_path / "does-not-exist"))

    class NoAdoption:
        async def adopt_local(self, *_args, **_kwargs):
            raise AssertionError("a missing root must not reach Git or repository registration")

    result = await link_project_parts(db, NoAdoption(), "p1")

    assert result == {
        "linked": {}, "already": [], "no_remote": [], "missing": ["blank", "gone"]}
    assert await db.list_github_repos() == []


async def test_linking_does_not_clone_publish_or_activate_issue_desk(db, tmp_path):
    await db.create_project("p1", "Acme", root_dir="")
    root = tmp_path / "existing-checkout"
    root.mkdir()
    await db.create_part("p1", "api", str(root))
    manager, runner = _manager(db, tmp_path, {
        str(root): (0, "git@github.com:acme/api.git\n", ""),
    })

    result = await link_project_parts(db, manager, "p1")

    assert result["linked"] == {"api": "acme__api"}
    row = await db.get_github_repo("acme__api")
    assert row["local_path"] == str(root)
    assert row["push_policy"] == "gated_pr"
    assert row["autonomy_level"] == "propose"
    assert row["desk_mode"] == "off"
    assert row["desk_scope"] == "all"
    assert row["desk_branch"] == ""
    assert row["desk_project_id"] == ""
    assert row["desk_hunt"] == 0
    # The recording runner permits only remote/ref reads, so this also proves no clone, fetch,
    # push, or other network publication command was attempted.
    assert runner.calls
    assert all(call[0] == "git" for call in runner.calls)
    assert not any(command in call[1]
                   for call in runner.calls
                   for command in ("clone", "fetch", "push", "pull", "ls-remote"))
    assert not (tmp_path / "glyph-workspace").exists()
