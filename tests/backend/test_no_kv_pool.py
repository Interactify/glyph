"""The model server owns its KV cache. Glyph keeps no pool of its own: a run launched beside others
keeps its window, and how many run at once is the server's `parallel`."""
from glyph import model_servers as ms


def _srv(parallel=4):
    return ms.ModelServer("primary", "P", "http://p/v1", "", parallel)


def test_a_server_has_no_kv_pool():
    assert not hasattr(_srv(), "kv_pool")
    assert not hasattr(ms, "configured_kv_pool") and not hasattr(ms, "clean_kv_pool")


def test_a_stored_kv_pool_is_ignored():
    rows = ms.normalize([{"id": "primary", "name": "P", "base_url": "http://p/v1", "parallel": 2,
                          "kv_pool": 1_040_000}])
    assert ms.stored_rows(rows) == [{"id": "primary", "name": "P", "base_url": "http://p/v1",
                                     "api_key": "", "parallel": 2}]
    assert "kv_pool" not in ms.public_rows(rows)[0]


def test_concurrent_budget_is_the_width_and_the_window(monkeypatch):
    s = _srv(parallel=4)
    monkeypatch.setattr(ms, "configured_parallel", lambda server: 4)
    assert ms.concurrent_budget(s, 6, 850_000) == (4, 850_000)
    assert ms.concurrent_budget(s, 2, 850_000) == (2, 850_000)


def test_a_run_keeps_its_window_beside_others(monkeypatch):
    s = _srv()
    monkeypatch.setattr(ms, "configured_parallel", lambda server: 4)
    monkeypatch.setattr(ms.SERVER_LOAD, "others", lambda server: 3)
    assert ms.concurrent_budget(s, 4, 850_000) == (4, 850_000)
    assert not hasattr(ms, "run_budget") and not hasattr(ms, "kv_share")
