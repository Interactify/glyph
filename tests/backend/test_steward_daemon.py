import pytest
from glyph.steward.daemon import StewardDaemon, cadence_interval


class FakeDB:
    def __init__(self, stewards):
        self._stewards = {s["project_id"]: s for s in stewards}
        self.sets = []

    async def list_enabled_stewards(self):
        return list(self._stewards.values())

    async def set_steward(self, project_id, **fields):
        self.sets.append((project_id, fields))
        self._stewards.setdefault(project_id, {"project_id": project_id}).update(fields)


def _daemon(db, running=(), started=None, clock=1000.0):
    started = started if started is not None else []

    async def start_shift(pid):
        started.append(pid)
        return {"ok": True, "state": "running"}
    d = StewardDaemon(db, start_shift=start_shift, is_running=lambda pid: pid in running,
                      now=lambda: clock)
    d._started = started
    return d


@pytest.mark.asyncio
async def test_starts_a_due_shift_and_reschedules():
    db = FakeDB([{"project_id": "p1", "cadence": "hourly", "next_shift_at": 0}])
    d = _daemon(db, clock=5000.0)
    started = await d.tick(5000.0)
    assert started == ["p1"] and d._started == ["p1"]
    # next shift is scheduled an hour out; last_shift stamped
    last = dict(db.sets)["p1"] if False else db.sets[0][1]
    assert last["next_shift_at"] == 5000.0 + cadence_interval("hourly")


@pytest.mark.asyncio
async def test_skips_when_not_due():
    db = FakeDB([{"project_id": "p1", "cadence": "daily", "next_shift_at": 9999999}])
    d = _daemon(db, clock=1000.0)
    assert await d.tick(1000.0) == [] and d._started == []
    assert db.sets == []                                    # untouched — not rescheduled


@pytest.mark.asyncio
async def test_skips_when_already_running():
    db = FakeDB([{"project_id": "p1", "cadence": "continuous", "next_shift_at": 0}])
    d = _daemon(db, running=("p1",), clock=1000.0)
    assert await d.tick(1000.0) == []                       # a shift is live → don't start a second
    assert db.sets == []


@pytest.mark.asyncio
async def test_off_cadence_never_starts():
    db = FakeDB([{"project_id": "p1", "cadence": "off", "next_shift_at": 0}])
    d = _daemon(db, clock=1000.0)
    assert await d.tick(1000.0) == []


@pytest.mark.asyncio
async def test_reschedules_even_when_start_fails_so_it_cannot_hot_loop():
    db = FakeDB([{"project_id": "p1", "cadence": "hourly", "next_shift_at": 0}])

    async def failing_start(pid):
        return {"ok": False, "error": "working tree not clean"}
    d = StewardDaemon(db, start_shift=failing_start, is_running=lambda pid: False, now=lambda: 2000.0)
    assert await d.tick(2000.0) == []                       # nothing "started" (it failed)
    assert db.sets[0][1]["next_shift_at"] == 2000.0 + cadence_interval("hourly")  # but rescheduled anyway
