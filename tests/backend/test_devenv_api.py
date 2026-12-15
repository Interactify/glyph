import json
import pytest
from glyph.persistence.db import Database


@pytest.fixture(autouse=True)
def _tmux_of_its_own(private_tmux, monkeypatch):
    """These routes ask the real tmux what is running. Asked of the person's default server they
    read (and could collide with) whatever runs there; asked of an empty server of the test's own,
    "nothing is running" is a fact the test built."""
    private_tmux.route_server(monkeypatch)


async def _setup(tmp_path, monkeypatch):
    from glyph import server
    code = tmp_path / "code"; code.mkdir()
    (code / "package.json").write_text(json.dumps({"scripts": {"dev": "next dev"}}))
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(code))
    server.app.state.db = db
    return server, str(code)


async def _setup_two_parts(tmp_path, monkeypatch):
    """A solution of two real repositories — the shape `_project_repo_parts` (and so every
    project-level devenv endpoint) resolves through `db.list_parts`, not `_improve_root`."""
    from glyph import server
    api = tmp_path / "api"; api.mkdir()
    web = tmp_path / "web"; web.mkdir()
    (api / "package.json").write_text(json.dumps({"scripts": {"dev": "uvicorn app:app"}}))
    (web / "package.json").write_text(json.dumps({"scripts": {"dev": "vite"}}))
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P")
    await db.create_part("p1", "api", str(api))
    await db.create_part("p1", "web", str(web))
    server.app.state.db = db
    return server, str(api), str(web)


@pytest.mark.asyncio
async def test_status_reports_the_resolved_plan(tmp_path, monkeypatch):
    server, code = await _setup(tmp_path, monkeypatch)
    res = await server.devenv_status("p1")
    assert [s["name"] for s in res["services"]] == ["dev"]
    assert res["services"][0]["where"] == "host"


@pytest.mark.asyncio
async def test_status_reports_live_state_when_nothing_is_running(tmp_path, monkeypatch):
    # Nothing was started, so the tmux session for this project doesn't exist: the correction's
    # whole point — live state, not just the static plan — must actually show up here.
    server, code = await _setup(tmp_path, monkeypatch)
    res = await server.devenv_status("p1")
    assert res["running"] is False
    assert res["services"][0]["state"] == "stopped"


@pytest.mark.asyncio
async def test_status_without_tmux_still_returns_the_plan(tmp_path, monkeypatch):
    server, code = await _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(server.shutil, "which", lambda n: None)
    res = await server.devenv_status("p1")
    assert res["ok"] is False and "tmux" in res["error"]
    assert res["running"] is False
    assert [s["name"] for s in res["services"]] == ["dev"]
    assert res["services"][0]["state"] == "unknown"


@pytest.mark.asyncio
async def test_start_refuses_without_tmux_and_says_so(tmp_path, monkeypatch):
    server, code = await _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(server.shutil, "which", lambda n: None)
    res = await server.devenv_start("p1")
    assert res["ok"] is False and "tmux" in res["error"]


@pytest.mark.asyncio
async def test_stop_refuses_without_tmux_and_says_so(tmp_path, monkeypatch):
    server, code = await _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(server.shutil, "which", lambda n: None)
    res = await server.devenv_stop("p1")
    assert res["ok"] is False and "tmux" in res["error"]


@pytest.mark.asyncio
async def test_output_rejects_a_service_name_not_in_the_plan(tmp_path, monkeypatch):
    server, code = await _setup(tmp_path, monkeypatch)
    res = await server.devenv_output("p1", "not-a-real-service")
    assert res["output"] == ""
    assert "no such service" in res["error"]


@pytest.mark.asyncio
async def test_readme_route_touches_nothing_on_disk_when_action_is_none(tmp_path, monkeypatch):
    """When nothing came up, `readme_action` returns "none" — the route must not open the file for
    writing at all. A real README in someone's repo is the one place a mistake here isn't ours to make."""
    import os
    server, code = await _setup(tmp_path, monkeypatch)
    readme_path = os.path.join(code, "README.md")
    original = "# P\n\nSome existing prose that must not be touched.\n"
    with open(readme_path, "w", encoding="utf-8") as f:
        f.write(original)
    before_mtime = os.path.getmtime(readme_path)

    all_timeout = [{"name": "dev", "state": "timeout", "start": "next dev", "reason": "waiting for 'ready in'"}]
    res = await server.devenv_readme("p1", {"services": all_timeout})

    assert res["action"] == "none"
    with open(readme_path, encoding="utf-8") as f:
        after = f.read()
    assert after == original
    assert os.path.getmtime(readme_path) == before_mtime


@pytest.mark.asyncio
async def test_status_without_tmux_reports_the_same_command_as_the_running_path(tmp_path, monkeypatch):
    """`start` is one field; it must not have two shapes depending only on whether tmux happens to
    be installed. An in-container service is launched via `docker exec`, and that is what both the
    tmux-present and tmux-absent branches must say."""
    server, code = await _setup(tmp_path, monkeypatch)
    import os
    os.makedirs(os.path.join(code, ".glyph"), exist_ok=True)
    with open(os.path.join(code, ".glyph", "dev-env.yaml"), "w") as f:
        f.write("services:\n  - name: dev\n    where: in-container\n    container: app\n"
                "    start: npm run dev\n")
    with_tmux = await server.devenv_status("p1")
    monkeypatch.setattr(server.shutil, "which", lambda n: None)
    without_tmux = await server.devenv_status("p1")
    assert without_tmux["services"][0]["start"] == with_tmux["services"][0]["start"]
    assert without_tmux["services"][0]["start"].startswith("docker exec -it app ")


@pytest.mark.asyncio
async def test_readme_refuses_a_file_it_cannot_decode_instead_of_mangling_it(tmp_path, monkeypatch):
    """The route reads the whole file and writes it back. A lenient decode would replace the byte it
    could not read with U+FFFD — permanently, in someone else's repo."""
    import os
    server, code = await _setup(tmp_path, monkeypatch)
    path = os.path.join(code, "README.md")
    original = b"# P\n\nlatin-1 prose: caf\xe9\n"
    with open(path, "wb") as f:
        f.write(original)
    ran = [{"name": "dev", "state": "ready", "start": "npm run dev", "reason": "saw 'ready in'"}]
    res = await server.devenv_readme("p1", {"services": ran})
    assert res["ok"] is False
    assert "UTF-8" in res["error"]
    with open(path, "rb") as f:
        assert f.read() == original


@pytest.mark.asyncio
async def test_readme_write_lands_the_new_text_and_leaves_no_temp_file_behind(tmp_path, monkeypatch):
    """A crash mid-write must leave the old README whole, not a truncated one — so the new text goes
    to a sibling temp file that is renamed into place, and nothing is left behind either way."""
    import os
    server, code = await _setup(tmp_path, monkeypatch)
    path = os.path.join(code, "README.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("# P\n\nExisting prose.\n")
    ran = [{"name": "dev", "state": "ready", "start": "npm run dev", "reason": "saw 'ready in'"}]
    res = await server.devenv_readme("p1", {"services": ran})
    assert res["action"] == "write"
    with open(path, encoding="utf-8") as f:
        after = f.read()
    assert "Existing prose." in after and "npm run dev" in after
    assert [n for n in os.listdir(code) if n.startswith(".README.md.")] == []


@pytest.mark.asyncio
async def test_a_failed_readme_write_leaves_the_original_intact(tmp_path, monkeypatch):
    import os
    server, code = await _setup(tmp_path, monkeypatch)
    path = os.path.join(code, "README.md")
    original = "# P\n\nExisting prose that must survive a crash.\n"
    with open(path, "w", encoding="utf-8") as f:
        f.write(original)
    real_replace = os.replace
    monkeypatch.setattr(os, "replace", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    ran = [{"name": "dev", "state": "ready", "start": "npm run dev", "reason": "saw 'ready in'"}]
    with pytest.raises(OSError):
        await server.devenv_readme("p1", {"services": ran})
    monkeypatch.setattr(os, "replace", real_replace)
    with open(path, encoding="utf-8") as f:
        assert f.read() == original
    assert [n for n in os.listdir(code) if n.startswith(".README.md.")] == []


# ---- a project made of several repositories -------------------------------------------------------

@pytest.mark.asyncio
async def test_status_unions_every_parts_plan_with_qualified_names(tmp_path, monkeypatch):
    server, api, web = await _setup_two_parts(tmp_path, monkeypatch)
    res = await server.devenv_status("p1")
    assert [s["name"] for s in res["services"]] == ["api/dev", "web/dev"]


@pytest.mark.asyncio
async def test_status_without_tmux_still_qualifies_names_for_a_multi_part_project(tmp_path, monkeypatch):
    server, api, web = await _setup_two_parts(tmp_path, monkeypatch)
    monkeypatch.setattr(server.shutil, "which", lambda n: None)
    res = await server.devenv_status("p1")
    assert res["ok"] is False and "tmux" in res["error"]
    assert [s["name"] for s in res["services"]] == ["api/dev", "web/dev"]
    assert all(s["state"] == "unknown" for s in res["services"])


@pytest.mark.asyncio
async def test_output_rejects_a_stale_unqualified_name_once_the_project_has_several_parts(tmp_path, monkeypatch):
    """The exact residual this feature must not reproduce: a name that named a service under the
    OLD single-part plan must not silently capture some other window once the plan is qualified —
    it must be refused as "no such service", the same refusal an unrelated name already gets."""
    server, api, web = await _setup_two_parts(tmp_path, monkeypatch)
    res = await server.devenv_output("p1", "dev")
    assert res["output"] == ""
    assert "no such service" in res["error"]


@pytest.mark.asyncio
async def test_output_accepts_the_qualified_name_the_plan_actually_uses(tmp_path, monkeypatch):
    server, api, web = await _setup_two_parts(tmp_path, monkeypatch)
    res = await server.devenv_output("p1", "api/dev")
    assert "error" not in res
