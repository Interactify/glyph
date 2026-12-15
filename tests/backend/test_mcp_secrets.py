import pytest_asyncio
from glyph.persistence.db import Database
from glyph.mcp.secrets import SecretStore


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


async def test_secret_store_set_get_delete(db):
    store = SecretStore(db)
    secret = "super-secret-token-value"
    await store.set("ref-1", secret)
    assert await store.get("ref-1") == secret
    await store.delete("ref-1")
    assert await store.get("ref-1") is None


async def test_secret_store_get_missing_returns_none(db):
    store = SecretStore(db)
    assert await store.get("nope") is None


async def test_secret_store_repr_hides_value(db):
    store = SecretStore(db)
    secret = "super-secret-token-value"
    await store.set("ref-1", secret)
    assert secret not in repr(store)
    assert repr(store) == "<SecretStore>"
