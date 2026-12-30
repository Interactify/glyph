import os
from pathlib import Path

from fastapi.testclient import TestClient
from glyph.server import app


def _repo(path: Path, *, git_file: bool = False, origin: str = "") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    if git_file:
        (path / ".git").write_text("gitdir: /some/other/worktree\n")
    else:
        (path / ".git").mkdir()
        (path / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        if origin:
            (path / ".git" / "config").write_text(f'[remote "origin"]\n\turl = {origin}\n')
    return path


def _project(client: TestClient, name: str, root: Path | None = None) -> str:
    body = {"name": name}
    if root is not None:
        body["root_dir"] = str(root)
    response = client.post("/api/projects", json=body)
    assert response.status_code == 200
    return response.json()["id"]


def _scan(client: TestClient, project_id: str) -> dict:
    response = client.post(f"/api/projects/{project_id}/parts/scan")
    assert response.status_code == 200
    return response.json()


def test_scan_recognizes_root_repository_without_adding_a_part(tmp_path):
    root = _repo(tmp_path / "solution")
    with TestClient(app) as client:
        project_id = _project(client, "Root repo", root)
        result = _scan(client, project_id)

        assert set(result) == {"ok", "root_dir", "repositories", "errors"}
        assert result["ok"] is True and result["root_dir"] == str(root)
        assert result["errors"] == []
        assert result["repositories"] == [{
            "path": str(root),
            "relative_path": ".",
            "name": "solution",
            "already_part": False,
            "name_conflict": False,
            "nested": False,
            "remote_owner": "",
            "remote_slug": "",
            "ownership": "local",
            "recommended": True,
        }]
        assert client.get(f"/api/projects/{project_id}/parts").json() == {"parts": []}


def test_scan_finds_multiple_subfolder_repositories_and_disambiguates_names(tmp_path):
    root = tmp_path / "solution"
    _repo(root / "one" / "shared")
    _repo(root / "two" / "shared", git_file=True)
    _repo(root / "node_modules" / "ignored")

    with TestClient(app) as client:
        result = _scan(client, _project(client, "Many repos", root))

    by_path = {repo["relative_path"]: repo for repo in result["repositories"]}
    assert set(by_path) == {"one/shared", "two/shared"}
    assert by_path["one/shared"]["name"] == "shared"
    assert by_path["two/shared"]["name"] == "shared-2"
    assert all(repo["nested"] is False for repo in result["repositories"])


def test_scan_recognizes_linked_worktree_git_file(tmp_path):
    root = tmp_path / "solution"
    linked = _repo(root / "linked", git_file=True)

    with TestClient(app) as client:
        result = _scan(client, _project(client, "Linked worktree", root))

    assert [repo["path"] for repo in result["repositories"]] == [str(linked)]
    assert result["repositories"][0]["relative_path"] == "linked"


def test_scan_marks_existing_paths_and_name_conflicts(tmp_path):
    root = tmp_path / "solution"
    taken = _repo(root / "taken")
    _repo(root / "api")
    _repo(root / "services" / "API")

    with TestClient(app) as client:
        project_id = _project(client, "Conflicts", root)
        assert client.post(f"/api/projects/{project_id}/parts", json={
            "name": "API", "root_dir": str(taken),
        }).json()["ok"] is True
        # Adding the first part mirrors it into projects.root_dir. Restore the solution root so
        # this scan can cover both folders; the endpoint itself must never do that mirror update.
        assert client.patch(f"/api/projects/{project_id}", json={
            "root_dir": str(root),
        }).json()["ok"] is True
        result = _scan(client, project_id)

    by_path = {repo["relative_path"]: repo for repo in result["repositories"]}
    assert by_path["taken"]["already_part"] is True
    assert by_path["taken"]["name_conflict"] is False
    assert by_path["api"]["already_part"] is False
    assert by_path["api"]["name_conflict"] is True
    # Case-insensitive disambiguation avoids colliding with the earlier `api` suggestion.
    assert by_path["services/API"]["name"] == "API-2"
    assert by_path["services/API"]["name_conflict"] is False


def test_scan_marks_repositories_nested_inside_discovered_repositories(tmp_path):
    root = tmp_path / "solution"
    _repo(root / "outer")
    _repo(root / "outer" / "inner", git_file=True)

    with TestClient(app) as client:
        result = _scan(client, _project(client, "Nested", root))

    by_path = {repo["relative_path"]: repo for repo in result["repositories"]}
    assert by_path["outer"]["nested"] is False
    assert by_path["outer/inner"]["nested"] is True


def test_scan_missing_project_and_roots_return_clear_failures(tmp_path):
    with TestClient(app) as client:
        unknown = _scan(client, "not-a-project")
        no_root = _scan(client, _project(client, "No root"))

        missing = tmp_path / "missing"
        missing.mkdir()
        project_id = _project(client, "Missing root", missing)
        missing.rmdir()
        absent = _scan(client, project_id)

    for result in (unknown, no_root, absent):
        assert result["ok"] is False
        assert result["error"]
        assert result["repositories"] == [] and result["errors"] == []
    assert unknown["error"] == "no such project"
    assert "no root directory" in no_root["error"]
    assert "does not exist" in absent["error"]


def test_scan_is_bounded_skips_junk_and_never_follows_symlinks(tmp_path, monkeypatch):
    from glyph import parts_scan

    root = tmp_path / "solution"
    root.mkdir()
    visible = _repo(root / "visible")
    _repo(root / "one" / "two" / "too-deep")
    _repo(root / "node_modules" / "ignored")
    outside = _repo(tmp_path / "outside")
    os.symlink(outside, root / "outside-link", target_is_directory=True)
    monkeypatch.setattr(parts_scan, "MAX_DEPTH", 1)

    with TestClient(app) as client:
        result = _scan(client, _project(client, "Safe scan", root))

    assert [repo["path"] for repo in result["repositories"]] == [str(visible)]
    assert str(outside) not in {repo["path"] for repo in result["repositories"]}
    assert result["errors"] == []


def test_scan_repository_limit_reports_incomplete_scan(tmp_path, monkeypatch):
    from glyph import parts_scan

    root = tmp_path / "solution"
    _repo(root / "one")
    _repo(root / "two")
    monkeypatch.setattr(parts_scan, "MAX_REPOSITORIES", 1)

    with TestClient(app) as client:
        result = _scan(client, _project(client, "Bounded scan", root))

    assert len(result["repositories"]) == 1
    assert result["repositories"][0]["relative_path"] == "one"
    assert len(result["errors"]) == 1
    assert "repository limit" in result["errors"][0]["message"]


def test_scan_reports_permission_error_and_keeps_other_repositories(tmp_path, monkeypatch):
    from glyph import parts_scan

    root = tmp_path / "solution"
    blocked = root / "blocked"
    blocked.mkdir(parents=True)
    good = _repo(root / "good")
    real_scandir = parts_scan.os.scandir

    def deny_blocked(path):
        if os.fspath(path) == str(blocked):
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_scandir(path)

    monkeypatch.setattr(parts_scan.os, "scandir", deny_blocked)
    with TestClient(app) as client:
        result = _scan(client, _project(client, "Partial scan", root))

    assert result["ok"] is True
    assert [repo["path"] for repo in result["repositories"]] == [str(good)]
    assert len(result["errors"]) == 1
    assert result["errors"][0]["path"] == str(blocked)
    assert "Permission denied" in result["errors"][0]["message"]


def test_scan_directory_limit_reports_incomplete_scan(tmp_path, monkeypatch):
    from glyph import parts_scan

    root = tmp_path / "solution"
    _repo(root / "one")
    _repo(root / "two")
    monkeypatch.setattr(parts_scan, "MAX_DIRECTORIES", 1)

    with TestClient(app) as client:
        result = _scan(client, _project(client, "Directory bounded scan", root))

    assert result["repositories"] == []
    assert len(result["errors"]) == 1
    assert "directory limit" in result["errors"][0]["message"]


def test_scan_skips_hidden_and_third_party_dirs_and_classifies_remote_ownership(tmp_path):
    from glyph.parts_scan import scan_repositories

    root = tmp_path / "workspace"
    _repo(root / "my-api", origin="git@github.com:Interactify/my-api.git")
    _repo(root / "borrowed-lib", origin="https://github.com/other-org/borrowed-lib.git")
    _repo(root / "local-only")
    _repo(root / ".claude" / "worktrees" / "scratch", git_file=True)
    _repo(root / "third_party" / "vendored", origin="https://github.com/other-org/vendored.git")

    result = scan_repositories(str(root), [], known_owners={"interactify"})
    by_path = {repo["relative_path"]: repo for repo in result["repositories"]}
    assert set(by_path) == {"my-api", "borrowed-lib", "local-only"}
    assert by_path["my-api"]["remote_slug"] == "Interactify/my-api"
    assert by_path["my-api"]["ownership"] == "owned"
    assert by_path["my-api"]["recommended"] is True
    assert by_path["borrowed-lib"]["remote_slug"] == "other-org/borrowed-lib"
    assert by_path["borrowed-lib"]["ownership"] == "external"
    assert by_path["borrowed-lib"]["recommended"] is False
    assert by_path["local-only"]["ownership"] == "local"
    assert by_path["local-only"]["recommended"] is True
