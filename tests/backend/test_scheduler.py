from glyph.agent.scheduler import Scheduler


class _FakeStore:
    def __init__(self):
        self.calls = []

    def archive_stale(self, days, now=None):
        self.calls.append(days)
        return ["StaleSkill"]


class _FakeEngine:
    def __init__(self, store):
        self._store = store

    def store_factory(self, pid):
        return self._store


class _FakeDB:
    async def list_projects(self, include_hidden=False):
        return [{"id": "p1"}]


async def test_sweep_archives_when_enabled():
    store = _FakeStore()
    sched = Scheduler(_FakeDB(), _FakeEngine(store), archive_days=lambda: 7)
    archived = await sched.maybe_sweep(now=1000.0)
    assert archived == ["StaleSkill"] and store.calls == [7]


async def test_sweep_disabled_when_days_zero():
    store = _FakeStore()
    sched = Scheduler(_FakeDB(), _FakeEngine(store), archive_days=lambda: 0)
    archived = await sched.maybe_sweep(now=1000.0)
    assert archived == [] and store.calls == []


async def test_sweep_respects_interval():
    store = _FakeStore()
    sched = Scheduler(_FakeDB(), _FakeEngine(store), archive_days=lambda: 7, sweep_interval=86400)
    await sched.maybe_sweep(now=1000.0)
    await sched.maybe_sweep(now=1000.0 + 10)
    assert store.calls == [7]


async def test_sweep_covers_the_hidden_project():
    """Skill hygiene is per project store, and No-project chats learn skills too."""
    seen = []

    class _DB:
        async def list_projects(self, include_hidden=False):
            return [{"id": "p1"}] + ([{"id": "no-project"}] if include_hidden else [])

    class _Engine(_FakeEngine):
        def store_factory(self, pid):
            seen.append(pid)
            return self._store
    sched = Scheduler(_DB(), _Engine(_FakeStore()), archive_days=lambda: 7)
    await sched.maybe_sweep(now=1000.0)
    assert seen == ["p1", "no-project"]
