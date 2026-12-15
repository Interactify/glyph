import pytest
from glyph.persistence.db import Database
from glyph.knowledge.components import ComponentStore


@pytest.fixture
async def project(tmp_path, monkeypatch):
    """Server + a repo with two obvious components. Closes the DB on teardown — aiosqlite's worker
    thread is non-daemon, so a test that leaks a connection hangs the whole pytest process at exit."""
    from glyph import server
    root = tmp_path / "code"
    (root / "src" / "api").mkdir(parents=True)
    (root / "src" / "store").mkdir(parents=True)
    (root / "src" / "store" / "__init__.py").write_text("def save(job): ...\n")
    (root / "src" / "api" / "routes.py").write_text("from src.store import save\n")
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "P", root_dir=str(root))
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    try:
        yield server, root
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_add_lists_and_deletes(project):
    server, root = project
    res = await server.add_component("p1", server.ComponentEdit(
        name="Api", purpose="serves requests", paths=["src/api"]))
    assert res["ok"] and res["components"][0]["id"] == "api"
    assert res["components"][0]["source"] == "declared"

    # the manifest is written into the user's repo, on purpose — it must be reviewable in a PR
    assert (root / "docs" / "components" / "manifest.json").is_file()

    listed = await server.get_components("p1")
    assert [c["id"] for c in listed["components"]] == ["api"]
    assert listed["count"] == 1

    await server.delete_component("p1", "api")
    assert (await server.get_components("p1"))["components"] == []


@pytest.mark.asyncio
async def test_errors_block_the_save(project):
    server, root = project
    await server.add_component("p1", server.ComponentEdit(name="Api", paths=["src/api"]))
    res = await server.add_component("p1", server.ComponentEdit(name="Other", paths=["src/api"]))
    assert res["ok"] is False and "both claim" in res["error"]
    assert [c.id for c in ComponentStore(str(root)).load()] == ["api"]     # nothing was written


@pytest.mark.asyncio
async def test_a_big_project_is_allowed(project):
    server, root = project
    for i in range(20):
        r = await server.add_component("p1", server.ComponentEdit(name=f"C{i}", paths=[f"src/c{i}"]))
        assert r["ok"], r.get("error")
    assert (await server.get_components("p1"))["count"] == 20


@pytest.mark.asyncio
async def test_patch_updates_and_keeps_declared(project):
    server, _ = project
    await server.add_component("p1", server.ComponentEdit(name="Api", paths=["src/api"]))
    await server.add_component("p1", server.ComponentEdit(name="Store", paths=["src/store"]))
    res = await server.patch_component("p1", "api", server.ComponentEdit(depends_on=["store"]))
    api = next(c for c in res["components"] if c["id"] == "api")
    assert api["depends_on"] == ["store"] and api["source"] == "declared"


@pytest.mark.asyncio
async def test_delete_drops_dangling_dependencies(project):
    server, _ = project
    await server.add_component("p1", server.ComponentEdit(name="Store", paths=["src/store"]))
    await server.add_component("p1", server.ComponentEdit(
        name="Api", paths=["src/api"], depends_on=["store"]))
    res = await server.delete_component("p1", "store")
    assert res["ok"] and res["components"][0]["depends_on"] == []


@pytest.mark.asyncio
async def test_view_carries_the_boundary_findings(project):
    server, _ = project
    await server.add_component("p1", server.ComponentEdit(name="Store", paths=["src/store"]))
    res = await server.add_component("p1", server.ComponentEdit(name="Api", paths=["src/api"]))
    rules = {f["rule_id"] for f in res["findings"]}
    assert "undeclared-dependency" in rules            # api imports store without declaring it
    fixed = await server.patch_component("p1", "api", server.ComponentEdit(depends_on=["store"]))
    assert fixed["findings"] == []


@pytest.mark.asyncio
async def test_contract_endpoint(project):
    server, _ = project
    await server.add_component("p1", server.ComponentEdit(name="Store", paths=["src/store"]))
    res = await server.get_component_contract("p1", "store")
    assert res["ok"] and any("save" in s for s in res["contract"]["symbols"])
    assert res["contract"]["derived"] is True
    missing = await server.get_component_contract("p1", "ghost")
    assert missing["ok"] is False


@pytest.mark.asyncio
async def test_no_components_is_a_clean_empty_state(project):
    server, _ = project
    res = await server.get_components("p1")
    assert res["ok"] and res["components"] == [] and res["findings"] == []
