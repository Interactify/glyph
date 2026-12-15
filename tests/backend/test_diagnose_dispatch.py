"""Creating the run: a session pointed at one checkout, and a brief that tells it what a good claim
looks like. Modelled on improve.dispatch.dispatch_review_run — create_session, working dir, enqueue."""
import pytest

from glyph.persistence.db import Database


class _Engine:
    def __init__(self):
        self.calls: list = []

    async def enqueue(self, session_id, project_id, text, **kw):
        self.calls.append({"session_id": session_id, "project_id": project_id,
                           "text": text, **kw})


@pytest.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "db.sqlite"))
    await d.create_project("p1", "Media", root_dir="")
    try:
        yield d
    finally:
        await d.close()


async def test_the_brief_names_the_repository_the_gap_and_the_other_parts(tmp_path):
    from glyph.improve.diagnose import brief_for
    text = brief_for("backend", str(tmp_path / "backend"),
                     [{"name": "website", "root_dir": str(tmp_path / "website")}],
                     ["4 http producer(s) declared in backend, and no http seam matched anywhere"])
    assert str(tmp_path / "backend") in text
    assert "website" in text and str(tmp_path / "website") in text
    assert "no http seam matched anywhere" in text
    assert "save_orientation" in text and "complete=true" in text
    # The measured guidance from §1.6, and the delegation discipline from §1.4d.
    assert "seeing less always looks like an improvement" in text
    assert "REPORT" in text
    # §4: nothing writes to the user's repositories.
    assert "Do NOT write" in text


async def test_dispatch_creates_a_diagnose_session_on_the_parts_checkout(db, tmp_path):
    from glyph.improve.diagnose import DIAGNOSE_KIND, dispatch_diagnostic_run, situation_fingerprint
    root = tmp_path / "backend"
    root.mkdir()
    part_id = await db.create_part("p1", "backend", str(root))
    part = await db.get_part(part_id)
    eng = _Engine()
    signals = ["4 http producer(s) declared in backend, and no http seam matched anywhere"]

    res = await dispatch_diagnostic_run(db, eng, "p1", part, signals, other_parts=[])
    assert res["ok"] and res["session_id"]

    sess = await db.get_session(res["session_id"])
    assert sess["kind"] == DIAGNOSE_KIND and sess["part_id"] == part_id
    assert sess["working_dir"] == str(root)
    assert situation_fingerprint(signals) in sess["brief"]
    assert eng.calls[0]["verify"] is False
    assert str(root) in eng.calls[0]["text"]


async def test_dispatch_refuses_a_part_whose_directory_is_gone(db, tmp_path):
    from glyph.improve.diagnose import dispatch_diagnostic_run
    part_id = await db.create_part("p1", "ghost", str(tmp_path / "never"))
    res = await dispatch_diagnostic_run(db, _Engine(), "p1", await db.get_part(part_id),
                                        ["something"], other_parts=[])
    assert res["ok"] is False and res["session_id"] is None


async def test_a_second_run_for_the_same_part_is_refused_while_the_first_is_open(db, tmp_path):
    """OrientationStore.save is read-modify-write with no lock, so two runs writing the same part
    would lose one another's claims."""
    from glyph.improve.diagnose import already_diagnosing, dispatch_diagnostic_run
    root = tmp_path / "backend"
    root.mkdir()
    part_id = await db.create_part("p1", "backend", str(root))
    part = await db.get_part(part_id)
    signals = ["something"]
    res = await dispatch_diagnostic_run(db, _Engine(), "p1", part, signals, other_parts=[])
    await db.set_session_status(res["session_id"], "running")
    assert await already_diagnosing(db, "p1", part_id, "whatever", has_orientation=False) is True


async def test_a_finished_run_that_wrote_nothing_is_not_relaunched_on_the_same_situation(db, tmp_path):
    """Gate 1 sees an unfinished run (an incomplete derived orientation) and retries it, which is
    right. A run that produced NO orientation leaves gate 1 nothing to see, so an unchanged
    situation would relaunch it forever."""
    from glyph.improve.diagnose import (already_diagnosing, dispatch_diagnostic_run,
                                        situation_fingerprint)
    root = tmp_path / "backend"
    root.mkdir()
    part_id = await db.create_part("p1", "backend", str(root))
    part = await db.get_part(part_id)
    signals = ["something"]
    fp = situation_fingerprint(signals)
    res = await dispatch_diagnostic_run(db, _Engine(), "p1", part, signals, other_parts=[])
    await db.set_session_status(res["session_id"], "done")

    assert await already_diagnosing(db, "p1", part_id, fp, has_orientation=False) is True
    # …but a part that DID get an (unfinished) orientation is retried, per §1.5.
    assert await already_diagnosing(db, "p1", part_id, fp, has_orientation=True) is False
    # …and a changed situation tries again.
    assert await already_diagnosing(db, "p1", part_id, situation_fingerprint(["else"]),
                                    has_orientation=False) is False


async def test_a_neighbours_claim_can_reopen_a_part_with_no_orientation_of_its_own(db, tmp_path):
    """Pins the bound from the Task 7 review correction: `unexplained_signals` gates at KIND level
    across the WHOLE solution (`matched: set[str]` in `unexplained_signals` is global, not
    per-canonical), so a seam that starts or stops matching ANYWHERE can flip whether an unrelated
    edge of the same kind, in a DIFFERENT part, gets reported at all. Because a matched edge is
    cross-part by construction (`_join` drops a same-part matched bucket only when the WHOLE bucket
    is single-part AND matched — an unmatched single-part bucket is kept), the flip can be caused by
    a claim on a part that shares no edge with the one whose fingerprint moves.

    Shape: three parts.
      - core produces GET /health.
      - gateway consumes it with a bare relative fetch('/health') — matches with NO orientation at
        all, so `matched` already contains "http" from turn one.
      - worker produces POST /tasks with no consumer anywhere. Its own edge is `unused-producer`,
        never `matched` — but because "http" is ALREADY in the global `matched` set (thanks to
        core+gateway), worker's producer-with-no-match signal is suppressed from the start. worker
        gets no orientation anywhere in this test.

    Recording a build_dir claim on GATEWAY (excluding the directory gateway's fetch call lives in)
    removes gateway's consumer site. core's /health producer is now an orphan — "http" drops out of
    the global `matched` set entirely — and worker's suppressed signal appears. worker's fingerprint
    changes and `already_diagnosing` reopens it, though worker has `has_orientation=False`
    throughout and nothing about worker's own code or orientation changed.

    The second half proves the bound holds rather than growing without limit: a THIRD scan, with no
    further orientation change, reproduces the identical signals — so once the neighbouring
    orientation content stops moving, worker's situation stabilises and the SPENT guard (a finished
    run against an unchanged fingerprint) correctly blocks a further re-fire."""
    from glyph.improve.diagnose import (already_diagnosing, dispatch_diagnostic_run,
                                        situation_fingerprint, unexplained_signals)
    from glyph.improve.integration_scan import scan
    from glyph.tools.save_orientation import SaveOrientationArgs, SaveOrientationTool

    code = tmp_path / "code"
    core, gateway, worker = code / "core", code / "gateway", code / "worker"
    for d in (core, gateway, worker / "_never"):
        d.mkdir(parents=True, exist_ok=True)
    (core / "routes.js").write_text(
        "app.get('/health', (req, res) => res.send('ok'));\n", encoding="utf-8")
    (gateway / "legacy").mkdir(parents=True, exist_ok=True)
    (gateway / "legacy" / "client.js").write_text("fetch('/health');\n", encoding="utf-8")
    (worker / "routes.js").write_text(
        "app.post('/tasks', (req, res) => res.send('ok'));\n", encoding="utf-8")

    parts = {"core": str(core), "gateway": str(gateway), "worker": str(worker)}
    worker_id = await db.create_part("p1", "worker", str(worker))
    worker_part = await db.get_part(worker_id)

    # Turn 1: no orientation anywhere. core+gateway already match on a bare relative path, so "http"
    # is already in the global matched set and worker's own unmatched producer is invisible.
    scan1 = scan(dict(parts))
    signals1 = unexplained_signals(scan1, "worker")
    assert signals1 == []
    fp1 = situation_fingerprint(signals1)
    assert await already_diagnosing(db, "p1", worker_id, fp1, has_orientation=False) is False

    # A run against GATEWAY — not worker — excludes the directory gateway's consumer call lives in.
    tool = SaveOrientationTool()
    tool.project_dir = str(tmp_path / "projdata")
    tool.project_id = "p1"
    tool.part = "gateway"
    tool.root = str(gateway)
    tool.parts = dict(parts)
    res = await tool.run(SaveOrientationArgs(claim="build_dir", value="legacy",
                                             evidence=["legacy/client.js"], complete=True))
    assert res["ok"] is True

    from glyph.knowledge.orientation import OrientationStore
    orientation = OrientationStore(str(tmp_path / "projdata")).load()
    assert "gateway" in orientation           # the claim landed where it was aimed

    # Turn 2: re-scan with gateway's orientation applied. core+gateway no longer match (gateway's
    # call site is excluded), "http" drops out of the global matched set, and worker's own
    # never-changed producer is now reported — purely because of gateway's claim.
    scan2 = scan(dict(parts), orientation=orientation)
    signals2 = unexplained_signals(scan2, "worker")
    assert signals2 != signals1 and signals2 != []
    assert any("worker" in s and "http" in s for s in signals2)
    fp2 = situation_fingerprint(signals2)
    assert fp2 != fp1

    # Nothing about worker moved, has_orientation for worker is still False — and yet it is now
    # eligible again.
    assert await already_diagnosing(db, "p1", worker_id, fp2, has_orientation=False) is False
    dispatched = await dispatch_diagnostic_run(db, _Engine(), "p1", worker_part, signals2,
                                               other_parts=[])
    assert dispatched["ok"]
    await db.set_session_status(dispatched["session_id"], "done")   # finished, wrote nothing

    # Turn 3: nothing changes — no new claim anywhere. The situation must stabilise, not keep
    # drifting: the same signals come back, and the SPENT guard now holds.
    scan3 = scan(dict(parts), orientation=orientation)
    signals3 = unexplained_signals(scan3, "worker")
    assert signals3 == signals2
    fp3 = situation_fingerprint(signals3)
    assert fp3 == fp2
    assert await already_diagnosing(db, "p1", worker_id, fp3, has_orientation=False) is True


async def test_a_neighbours_claim_can_reopen_a_part_by_silencing_only_ONE_of_its_signals(db, tmp_path):
    """Fix round 1 finding: a disappearing signal does NOT only ever remove eligibility — it re-fires
    too, whenever it was not the part's only signal. Reproduced against the shipped code before this
    test existed:

        fp_old = situation_fingerprint(["3 http producer(s)...", "2 event producer(s)..."])
        fp_new = situation_fingerprint(["2 event producer(s)..."])   # http vanished, event did not
        already_diagnosing(fp_old, has_orientation=False) -> True     # blocked
        already_diagnosing(fp_new, has_orientation=False) -> False    # RE-FIRES

    `unexplained_signals` evaluates each kind independently against one GLOBAL `matched` set, so a
    neighbour's claim can silence ONE of a part's several signals while the others survive — the list
    shrinks but does not empty, gate 2 still has something to dispatch, and the fingerprint changed.
    The previous test in this file (`..._can_reopen_a_part_with_no_orientation_of_its_own`) proves
    the boundary case, where the vanishing signal WAS the sole one and the list empties to `[]` —
    that one stays correct and is not weakened here; this is the general case sitting alongside it.

    Shape: three parts, and this time worker starts with TWO signals of different kinds.
      - core produces GET /health.
      - gateway calls it with an ABSOLUTE url, `fetch("https://api.example.com/health")` — with no
        orientation this does NOT match (the host stays embedded in the path), so turn one's global
        `matched` set has neither "http" nor "event" in it.
      - worker produces POST /tasks (kind http) AND emits `task:done` (kind event) — both orphaned,
        both unmatched, both signalled at turn one.

    Recording an own_host claim on GATEWAY (not worker) makes gateway's absolute call resolve to
    `/health` and match core's producer. "http" enters the global matched set; worker's http signal
    is silenced. worker's event signal is untouched by any of this — it survives. worker's signal
    list goes from two items to one, never to `[]`, and `already_diagnosing` reopens it though
    worker's own code and orientation never changed.

    The close proves the same bound as the other direction: a further scan with no new claim
    reproduces the one remaining signal exactly, and the SPENT guard re-closes rather than staying
    open."""
    from glyph.improve.diagnose import (already_diagnosing, dispatch_diagnostic_run,
                                        situation_fingerprint, unexplained_signals)
    from glyph.improve.integration_scan import scan
    from glyph.knowledge.orientation import OrientationStore
    from glyph.tools.save_orientation import SaveOrientationArgs, SaveOrientationTool

    code = tmp_path / "code"
    core, gateway, worker = code / "core", code / "gateway", code / "worker"
    for d in (core, gateway, worker):
        d.mkdir(parents=True, exist_ok=True)
    (core / "routes.js").write_text(
        "app.get('/health', (req, res) => res.send('ok'));\n", encoding="utf-8")
    (gateway / "client.js").write_text(
        'fetch("https://api.example.com/health");\n', encoding="utf-8")
    (worker / "routes.js").write_text(
        "app.post('/tasks', (req, res) => res.send('ok'));\n", encoding="utf-8")
    (worker / "events.js").write_text(
        "io.emit('task:done', { id: 1 });\n", encoding="utf-8")

    parts = {"core": str(core), "gateway": str(gateway), "worker": str(worker)}
    worker_id = await db.create_part("p1", "worker", str(worker))
    worker_part = await db.get_part(worker_id)

    # Turn 1: no orientation anywhere. gateway's absolute call does not resolve, so nothing of kind
    # http or event is matched anywhere — worker signals on BOTH of its own unmatched producers.
    scan1 = scan(dict(parts))
    signals1 = unexplained_signals(scan1, "worker")
    assert len(signals1) == 2
    assert any("http" in s for s in signals1) and any("event" in s for s in signals1)
    fp1 = situation_fingerprint(signals1)
    assert await already_diagnosing(db, "p1", worker_id, fp1, has_orientation=False) is False
    dispatched1 = await dispatch_diagnostic_run(db, _Engine(), "p1", worker_part, signals1,
                                                other_parts=[])
    assert dispatched1["ok"]
    await db.set_session_status(dispatched1["session_id"], "done")   # finished, wrote nothing
    assert await already_diagnosing(db, "p1", worker_id, fp1, has_orientation=False) is True

    # A run against GATEWAY — not worker — records the host that resolves its absolute call.
    tool = SaveOrientationTool()
    tool.project_dir = str(tmp_path / "projdata")
    tool.project_id = "p1"
    tool.part = "gateway"
    tool.root = str(gateway)
    tool.parts = dict(parts)
    res = await tool.run(SaveOrientationArgs(claim="own_host", value="api.example.com",
                                             evidence=["client.js"], complete=True))
    assert res["ok"] is True
    orientation = OrientationStore(str(tmp_path / "projdata")).load()
    assert "gateway" in orientation           # the claim landed where it was aimed

    # Turn 2: re-scan with gateway's orientation applied. core+gateway NOW match on /health, "http"
    # enters the global matched set, and worker's http signal is silenced — but its event signal,
    # untouched by anything gateway did, survives. The list shrinks; it does not empty.
    scan2 = scan(dict(parts), orientation=orientation)
    signals2 = unexplained_signals(scan2, "worker")
    assert len(signals2) == 1
    assert "event" in signals2[0] and "worker" in signals2[0]
    assert not any("http" in s for s in signals2)
    fp2 = situation_fingerprint(signals2)
    assert fp2 != fp1

    # Nothing about worker moved, has_orientation for worker is still False — and yet the shrunk (not
    # emptied) list re-opens it: this is the general case the fix-round finding was about.
    assert await already_diagnosing(db, "p1", worker_id, fp2, has_orientation=False) is False
    dispatched2 = await dispatch_diagnostic_run(db, _Engine(), "p1", worker_part, signals2,
                                                other_parts=[])
    assert dispatched2["ok"]
    await db.set_session_status(dispatched2["session_id"], "done")   # finished, wrote nothing

    # Turn 3: nothing changes — no new claim anywhere. The situation must stabilise, not keep
    # drifting: the same one signal comes back, and the SPENT guard now holds.
    scan3 = scan(dict(parts), orientation=orientation)
    signals3 = unexplained_signals(scan3, "worker")
    assert signals3 == signals2
    fp3 = situation_fingerprint(signals3)
    assert fp3 == fp2
    assert await already_diagnosing(db, "p1", worker_id, fp3, has_orientation=False) is True
