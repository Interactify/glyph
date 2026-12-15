"""The scan's tail: publishing a result, and (from Task 10) deciding whether to diagnose."""
import json

import pytest

from glyph.persistence.db import Database
from tests.backend.multirepo_fixture import build_multirepo


@pytest.fixture
async def srv(tmp_path, monkeypatch):
    from glyph import server
    db = await Database.connect(str(tmp_path / "db.sqlite"))
    await db.create_project("p1", "Media", root_dir="")
    server.app.state.db = db
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / "app" / pid))
    try:
        yield server, db, tmp_path
    finally:
        await db.close()


def test_publish_scan_writes_the_map_the_proposals_and_one_broadcast(tmp_path):
    from glyph.improve.diagnose import publish_scan
    from glyph.knowledge.improve import ProposalStore

    result = {"edges": [{"kind": "http", "method": "GET", "canonical": "/api/ghost",
                         "state": "orphan-consumer", "confidence": "low", "producers": [],
                         "consumers": [{"part": "website", "role": "consumes", "kind": "http",
                                        "canonical": "/api/ghost", "method": "GET",
                                        "file": "src/api.ts", "line": 3, "fields": [],
                                        "parsed": False}]}],
              "unchecked": {}, "skipped": [], "parts": ["backend", "website"],
              "counts": {"orphan-consumer": 1, "skipped": 0}, "oriented": []}
    sent: list = []
    publish_scan(str(tmp_path), "p1", result, sent.append)

    on_disk = json.loads((tmp_path / "integrations_scan.json").read_text(encoding="utf-8"))
    assert on_disk["counts"] == result["counts"]
    assert [p.category for p in ProposalStore(str(tmp_path)).load()] == ["integration"]
    assert sent == [{"type": "integrations_updated", "project_id": "p1"}]


def test_publish_scan_survives_a_broadcast_that_raises(tmp_path):
    """The map is the artifact. A websocket hub that is mid-teardown must not lose the write."""
    from glyph.improve.diagnose import publish_scan

    def boom(_data):
        raise RuntimeError("hub gone")

    publish_scan(str(tmp_path), "p1", {"edges": [], "unchecked": {}, "skipped": [],
                                       "parts": [], "counts": {}, "oriented": []}, boom)
    assert (tmp_path / "integrations_scan.json").is_file()


async def test_the_endpoint_publishes_through_the_same_function(srv, monkeypatch):
    server, db, tmp_path = srv
    parts = build_multirepo(tmp_path / "code")
    for name, root in parts.items():
        await db.create_part("p1", name, str(root))
    seen: list = []
    monkeypatch.setattr("glyph.improve.diagnose.publish_scan",
                        lambda *a, **k: seen.append(a[1]))
    res = await server.run_integration_scan("p1")
    assert res["ok"] and seen == ["p1"]


class _Engine:
    def __init__(self):
        self.calls: list = []

    async def enqueue(self, session_id, project_id, text, **kw):
        self.calls.append(session_id)


def _unexplained_multirepo(tmp_path):
    """A solution where HTTP genuinely does not join: the backend declares `me`, the website calls
    `/api/me`. That is the real 0-matched situation the orientation exists to close."""
    parts = build_multirepo(tmp_path / "code")
    (parts["backend"] / "routes" / "api.php").write_text(
        "<?php\nRoute::get('me', [MeController::class, 'show']);\n", encoding="utf-8")
    (parts["website"] / "src" / "api.ts").write_text(
        "export const me = () => fetch('/api/me')\n", encoding="utf-8")
    (parts["website"] / "src" / "live.ts").unlink()
    return parts


async def test_a_part_that_is_unexplained_and_did_not_line_up_gets_a_run(srv, tmp_path):
    from glyph.improve.diagnose import DIAGNOSE_KIND, maybe_diagnose
    from glyph.improve.integration_scan import scan
    server, db, _tmp = srv
    parts = _unexplained_multirepo(tmp_path)
    for name, root in parts.items():
        await db.create_part("p1", name, str(root))
    result = scan({n: str(p) for n, p in parts.items()})
    eng = _Engine()

    started = await maybe_diagnose(db, eng, "p1", result,
                                   project_dir_path=str(tmp_path / "app"))
    assert started and len(eng.calls) == len(started)
    kinds = {s["kind"] for s in await db.list_sessions("p1")}
    assert kinds == {DIAGNOSE_KIND}


async def test_at_most_a_fixed_number_of_parts_per_scan(srv, tmp_path):
    """Fix round 1, Important 2a: `<=` is true for any value including a raised one, so it does not
    defend the constant. Pin both the constant's value and the actual count it produces, so bumping
    `MAX_PER_SCAN` is a deliberate act that breaks a test rather than a silent cost increase."""
    from glyph.improve.diagnose import MAX_PER_SCAN, maybe_diagnose
    from glyph.improve.integration_scan import scan
    server, db, _tmp = srv
    assert MAX_PER_SCAN == 2
    parts = _unexplained_multirepo(tmp_path)
    for name, root in parts.items():
        await db.create_part("p1", name, str(root))
    result = scan({n: str(p) for n, p in parts.items()})
    started = await maybe_diagnose(db, _Engine(), "p1", result,
                                   project_dir_path=str(tmp_path / "app"))
    assert len(started) == MAX_PER_SCAN


async def test_the_cap_counts_dispatches_not_candidates_looked_at(srv, tmp_path, monkeypatch):
    """Fix round 1, Important 2b: a part already mid-diagnosis is filtered by `already_diagnosing`
    for free. If the cap counted CANDIDATES walked rather than runs actually dispatched, that free
    filter would eat into the two slots meant for parts that still need one — the fixture's four
    candidates would only leave one dispatchable instead of two. `website` is unexplained, has a
    signal, and is first in insertion order, so it reaches the cap check before anything else does."""
    from glyph.improve.diagnose import DIAGNOSE_KIND, MAX_PER_SCAN, maybe_diagnose
    from glyph.improve.integration_scan import scan
    server, db, _tmp = srv
    parts = _unexplained_multirepo(tmp_path)
    part_ids = {}
    for name, root in parts.items():
        part_ids[name] = await db.create_part("p1", name, str(root))
    result = scan({n: str(p) for n, p in parts.items()})
    assert list(parts)[0] == "website"

    await db.create_session("s-running", "p1", "Diagnose: website", kind=DIAGNOSE_KIND,
                            part_id=part_ids["website"])
    await db.set_session_status("s-running", "running")

    started = await maybe_diagnose(db, _Engine(), "p1", result,
                                   project_dir_path=str(tmp_path / "app"))
    assert "website" not in started
    assert len(started) == MAX_PER_SCAN


async def test_a_declared_orientation_stops_a_run_for_that_part(srv, tmp_path):
    from glyph.improve.diagnose import maybe_diagnose
    from glyph.improve.integration_scan import scan
    from glyph.knowledge.orientation import Orientation, OrientationStore
    server, db, _tmp = srv
    parts = _unexplained_multirepo(tmp_path)
    for name, root in parts.items():
        await db.create_part("p1", name, str(root))
    store = OrientationStore(str(tmp_path / "app"))
    for name in parts:
        store.save(Orientation(part=name, source="declared", note="a human wrote this"))
    result = scan({n: str(p) for n, p in parts.items()})
    assert await maybe_diagnose(db, _Engine(), "p1", result,
                                project_dir_path=str(tmp_path / "app")) == []


async def test_nothing_to_explain_costs_a_record_rather_than_a_run(srv, tmp_path):
    """A part whose seams already join qualifies on gate 1 forever otherwise, and paying a model to
    reach 'nothing here needed explaining' every time the user presses Scan is not honest."""
    from glyph.improve.diagnose import EMPTY_NOTE, maybe_diagnose
    from glyph.knowledge.orientation import OrientationStore
    server, db, _tmp = srv
    (tmp_path / "quiet").mkdir()
    await db.create_part("p1", "quiet", str(tmp_path / "quiet"))
    result = {"edges": [], "unchecked": {}, "skipped": [], "parts": ["quiet"], "counts": {},
              "oriented": []}
    eng = _Engine()
    assert await maybe_diagnose(db, eng, "p1", result,
                                project_dir_path=str(tmp_path / "app")) == []
    assert eng.calls == []
    o = OrientationStore(str(tmp_path / "app")).get("quiet")
    assert o.source == "derived" and o.complete is True and o.note == EMPTY_NOTE


async def test_the_scan_endpoint_evaluates_the_trigger_and_the_re_scan_does_not(srv, tmp_path,
                                                                                monkeypatch):
    """§1.7: a diagnostic run never causes another diagnostic run. publish_scan — the function the
    tool calls after it re-measures — must not be able to reach maybe_diagnose."""
    import inspect

    from glyph.improve import diagnose
    server, db, _tmp = srv
    parts = _unexplained_multirepo(tmp_path)
    for name, root in parts.items():
        await db.create_part("p1", name, str(root))
    seen: list = []
    monkeypatch.setattr(diagnose, "maybe_diagnose",
                        lambda *a, **k: seen.append(a[2]) or [])
    res = await server.run_integration_scan("p1")
    assert res["ok"] and seen == ["p1"]
    assert "maybe_diagnose" not in inspect.getsource(diagnose.publish_scan)


async def test_a_scan_still_returns_when_there_is_no_engine(srv, tmp_path, monkeypatch):
    """The endpoint is reachable before app.state.engine exists — during startup, from the CLI, and
    in every test that calls it directly. A scan that finished must not report itself failed."""
    server, db, _tmp = srv
    monkeypatch.delattr(server.app.state, "engine", raising=False)
    parts = _unexplained_multirepo(tmp_path)
    for name, root in parts.items():
        await db.create_part("p1", name, str(root))
    res = await server.run_integration_scan("p1")
    assert res["ok"] and res["counts"]


async def test_a_raising_dispatch_does_not_cost_the_rest_of_the_pass(srv, tmp_path):
    """Fix round 1, Important 1: `dispatch_diagnostic_run` had no per-part guard, so one part's
    raising `enqueue` would abort the loop for every part after it — and the only report was a
    `print()` reaching nothing the user is looking at. `alpha`'s dispatch raises; `beta` must still
    get a run, and the feed must carry an error line naming `alpha`."""
    from glyph.improve.diagnose import log_lines, maybe_diagnose
    server, db, _tmp = srv
    names = ["alpha", "beta"]
    for name in names:
        root = tmp_path / name
        root.mkdir()
        await db.create_part("p1", name, str(root))
    result = {
        "edges": [
            {"kind": "http", "state": "orphan-producer", "producers": [{"part": "alpha"}],
             "consumers": []},
            {"kind": "grpc", "state": "orphan-producer", "producers": [{"part": "beta"}],
             "consumers": []},
        ],
        "unchecked": {}, "skipped": [], "parts": names, "counts": {}, "oriented": [],
    }

    class _RaisingFirstEngine:
        def __init__(self):
            self.calls: list = []

        async def enqueue(self, session_id, project_id, text, **kw):
            self.calls.append(session_id)
            if len(self.calls) == 1:
                raise RuntimeError("queue is down")

    eng = _RaisingFirstEngine()
    started = await maybe_diagnose(db, eng, "p1", result, project_dir_path=str(tmp_path / "app"))
    assert started == ["beta"]
    assert len(eng.calls) == 2
    errors = [line for line in log_lines("p1") if line["kind"] == "error"]
    assert errors and "alpha" in errors[0]["text"]


def _matched_count(result: dict) -> int:
    return int((result.get("counts") or {}).get("matched", 0))


async def test_an_incomplete_claim_that_already_closed_the_gap_is_kept_not_wiped(srv, tmp_path):
    """Fix round 1, CRITICAL. A run that died mid-way left an INCOMPLETE derived row holding a
    path_prefix claim — the claim already makes backend's http seam match (`matched` 4 -> 5) and
    gate 2 (`unexplained_signals`) is correctly empty for backend as a result. Gate 1 still fires,
    because the row is incomplete. The pre-fix code wrote a FRESH empty `Orientation`, discarding
    `path_prefixes` and `evidence` — the very next scan would show `matched` fall back to 4, and the
    finished, complete, evidence-free replacement row can never go stale, so it stays wrong forever."""
    from glyph.improve.diagnose import maybe_diagnose, unexplained_signals
    from glyph.improve.integration_scan import scan
    from glyph.knowledge.orientation import Evidence, Orientation, OrientationStore, sha_of
    server, db, _tmp = srv
    parts = _unexplained_multirepo(tmp_path)
    for name, root in parts.items():
        await db.create_part("p1", name, str(root))
    app_dir = str(tmp_path / "app")
    store = OrientationStore(app_dir)
    ev_path = "routes/api.php"
    claim = [{"files": "routes/api.php", "prefix": "/api"}]
    store.save(Orientation(
        part="backend", path_prefixes=claim,
        evidence=[Evidence(path=ev_path, sha=sha_of(str(parts["backend"] / ev_path)))],
        source="derived", complete=False))

    roots = {n: str(p) for n, p in parts.items()}
    result = scan(roots, orientation=store.load())
    assert _matched_count(result) == 5
    assert unexplained_signals(result, "backend") == []

    await maybe_diagnose(db, _Engine(), "p1", result, project_dir_path=app_dir)

    kept = store.get("backend")
    assert kept is not None
    assert kept.path_prefixes == claim
    assert kept.complete is True

    still = scan(roots, orientation=store.load())
    assert _matched_count(still) == 5


async def test_a_finished_claim_whose_file_merely_went_stale_is_kept_not_wiped(srv, tmp_path):
    """Fix round 1, CRITICAL, second repro: no dead run needed. A COMPLETE derived row's claim
    already made backend's seam match; the user then merely edits the cited file (a comment is
    enough) so its hash no longer matches the recorded evidence. Gate 1 fires on staleness alone;
    gate 2 is still empty, because the claim's effect on matching does not depend on the comment.
    The pre-fix code destroyed the claim on this path exactly as in the incomplete-row case."""
    from glyph.improve.diagnose import maybe_diagnose, unexplained_signals
    from glyph.improve.integration_scan import scan
    from glyph.knowledge.orientation import Evidence, Orientation, OrientationStore, sha_of
    server, db, _tmp = srv
    parts = _unexplained_multirepo(tmp_path)
    for name, root in parts.items():
        await db.create_part("p1", name, str(root))
    app_dir = str(tmp_path / "app")
    store = OrientationStore(app_dir)
    ev_path = "routes/api.php"
    ev_file = parts["backend"] / ev_path
    claim = [{"files": "routes/api.php", "prefix": "/api"}]
    store.save(Orientation(
        part="backend", path_prefixes=claim,
        evidence=[Evidence(path=ev_path, sha=sha_of(str(ev_file)))],
        source="derived", complete=True))
    roots = {n: str(p) for n, p in parts.items()}
    baseline = scan(roots, orientation=store.load())
    assert _matched_count(baseline) == 5

    ev_file.write_text(ev_file.read_text(encoding="utf-8") + "// just a comment\n", encoding="utf-8")

    result = scan(roots, orientation=store.load())
    assert _matched_count(result) == 5
    assert unexplained_signals(result, "backend") == []

    await maybe_diagnose(db, _Engine(), "p1", result, project_dir_path=app_dir)

    kept = store.get("backend")
    assert kept is not None
    assert kept.path_prefixes == claim
    assert kept.complete is True

    still = scan(roots, orientation=store.load())
    assert _matched_count(still) == 5


async def test_a_build_dir_claim_is_left_untouched_not_reverified(srv, tmp_path):
    """Fix round 2. `build_dir` is SUBTRACTIVE: `integration_scan.is_skipped` filters its files out
    BEFORE any extractor runs, so an over-broad claim is invisible to a scan, not verified-clean by
    one. An empty-signals scan cannot check it, so this row must be left exactly as it is — no
    re-hash, no complete=True — even though it holds a real, previously-recorded claim."""
    from glyph.improve.diagnose import maybe_diagnose
    from glyph.knowledge.orientation import Evidence, Orientation, OrientationStore, sha_of
    server, db, _tmp = srv
    root = tmp_path / "site"
    root.mkdir()
    await db.create_part("p1", "site", str(root))
    cfg = root / "build.config.js"
    cfg.write_text("module.exports = { outDir: 'dist' }\n", encoding="utf-8")
    stale_sha = sha_of(str(cfg))
    cfg.write_text(cfg.read_text(encoding="utf-8") + "// edited after the claim was recorded\n",
                   encoding="utf-8")
    app_dir = str(tmp_path / "app")
    store = OrientationStore(app_dir)
    store.save(Orientation(part="site", build_dirs=["dist"],
                           evidence=[Evidence(path="build.config.js", sha=stale_sha)],
                           source="derived", complete=False))
    result = {"edges": [], "unchecked": {}, "skipped": [], "parts": ["site"], "counts": {},
              "oriented": []}

    started = await maybe_diagnose(db, _Engine(), "p1", result, project_dir_path=app_dir)

    assert started == []
    kept = store.get("site")
    assert kept is not None
    assert kept.build_dirs == ["dist"]
    assert kept.evidence == [Evidence(path="build.config.js", sha=stale_sha)]
    assert kept.complete is False


async def test_a_path_prefix_claim_under_the_same_conditions_is_still_reverified(srv, tmp_path):
    """Guard against over-correcting round 2: only a row carrying a build_dir claim is withheld. A
    purely additive row under the identical stale-evidence, empty-signals shape must still be
    re-hashed and marked complete, as round 1 established."""
    from glyph.improve.diagnose import REVERIFIED_NOTE, maybe_diagnose
    from glyph.knowledge.orientation import Evidence, Orientation, OrientationStore, sha_of
    server, db, _tmp = srv
    root = tmp_path / "site"
    root.mkdir()
    await db.create_part("p1", "site", str(root))
    cfg = root / "routes.php"
    cfg.write_text("<?php // routes\n", encoding="utf-8")
    stale_sha = sha_of(str(cfg))
    cfg.write_text(cfg.read_text(encoding="utf-8") + "// edited after the claim was recorded\n",
                   encoding="utf-8")
    fresh_sha = sha_of(str(cfg))
    app_dir = str(tmp_path / "app")
    store = OrientationStore(app_dir)
    claim = [{"files": "routes.php", "prefix": "/api"}]
    store.save(Orientation(part="site", path_prefixes=claim,
                           evidence=[Evidence(path="routes.php", sha=stale_sha)],
                           source="derived", complete=False))
    result = {"edges": [], "unchecked": {}, "skipped": [], "parts": ["site"], "counts": {},
              "oriented": []}

    started = await maybe_diagnose(db, _Engine(), "p1", result, project_dir_path=app_dir)

    assert started == []
    kept = store.get("site")
    assert kept is not None
    assert kept.path_prefixes == claim
    assert kept.evidence == [Evidence(path="routes.php", sha=fresh_sha)]
    assert kept.complete is True
    assert REVERIFIED_NOTE in kept.note


async def test_a_claim_whose_evidence_file_is_gone_is_not_reverified_over_three_scans(srv, tmp_path):
    """WHOLE-BRANCH review, IMPORTANT 1: the counterexample the round-2 ruling asked for and did not
    get. That ruling partitioned claims into additive and subtractive; what it also had to ask is
    whether the evidence is still READABLE.

    Shape: a purely additive `path_prefix` row — so it takes the re-verify branch, not the build_dir
    one — whose cited file has been DELETED. `confine_evidence(require_readable=True)` exists
    precisely to refuse this (`save_orientation` calls it that way, and says why: "a derived
    orientation resting on an unreadable file would be unexplained forever"), but the re-verify
    branch re-hashed with a bare `sha_of`, which returns "" for a file it cannot read.

    Three things went wrong at once, and all three are asserted here across three scans:
      - `sha=""` was written — the exact value `save_orientation`'s guard exists to refuse, and which
        `stale_evidence` reads as stale, so the row could never be explained again;
      - the row was written `complete=True` AND permanently stale, so it re-entered this branch on
        every scan;
      - and so REVERIFIED_NOTE accreted ~209 characters per Scan press, forever, into a durable
        artifact the OrientationCard renders — while asserting "this scan applied them and found
        nothing left to explain" about a part whose evidence is gone and which therefore has no
        producers at all.

    Measured before the fix: note_len 208 → 417 → 626, evidence [('routes.php', '')], complete=True.
    """
    from glyph.improve.diagnose import REVERIFIED_NOTE, maybe_diagnose
    from glyph.knowledge.orientation import Evidence, Orientation, OrientationStore, sha_of
    server, db, _tmp = srv
    root = tmp_path / "site"
    root.mkdir()
    await db.create_part("p1", "site", str(root))
    cfg = root / "routes.php"
    cfg.write_text("<?php // routes\n", encoding="utf-8")
    recorded_sha = sha_of(str(cfg))
    assert recorded_sha, "sanity: the file was readable when the claim was recorded"
    cfg.unlink()                                    # …and then it went away entirely

    app_dir = str(tmp_path / "app")
    store = OrientationStore(app_dir)
    claim = [{"files": "routes.php", "prefix": "/api"}]
    store.save(Orientation(part="site", path_prefixes=claim,
                           evidence=[Evidence(path="routes.php", sha=recorded_sha)],
                           source="derived", complete=True))
    result = {"edges": [], "unchecked": {}, "skipped": [], "parts": ["site"], "counts": {},
              "oriented": []}

    note_lengths = []
    for _turn in range(3):
        started = await maybe_diagnose(db, _Engine(), "p1", result, project_dir_path=app_dir)
        assert started == []                        # gate 2 is empty: nothing to dispatch, as before
        kept = store.get("site")
        assert kept is not None
        assert kept.path_prefixes == claim, "the claim itself is never destroyed"
        assert [e.sha for e in kept.evidence] != [""], (
            "an empty sha is a failed write, not a stale claim — it must never be recorded")
        assert kept.evidence == [Evidence(path="routes.php", sha=recorded_sha)], (
            "an unreadable file must leave the row untouched, exactly as the build_dir branch does")
        assert kept.complete is True, "complete is left unchanged, not asserted afresh"
        assert REVERIFIED_NOTE not in kept.note, (
            "nothing was re-verified: the evidence is gone, so the note would assert the opposite "
            "of what the record can support")
        note_lengths.append(len(kept.note))

    assert note_lengths == [0, 0, 0], (
        f"the note grew across scans into a durable artifact: {note_lengths}")


async def test_the_reverified_note_is_written_once_however_many_times_a_part_goes_stale(srv,
                                                                                        tmp_path):
    """The other half of IMPORTANT 1: the note must not accrete on the path that DOES survive.

    A row can legitimately reach the re-verify branch many times over a project's life — every time
    the user edits a cited file, its hash moves, gate 1 fires on staleness and gate 2 is still empty.
    Appending unconditionally makes a durable, user-visible record grow by one paragraph per edit,
    each copy saying exactly what the one above it said."""
    from glyph.improve.diagnose import REVERIFIED_NOTE, maybe_diagnose
    from glyph.knowledge.orientation import Evidence, Orientation, OrientationStore, sha_of
    server, db, _tmp = srv
    root = tmp_path / "site"
    root.mkdir()
    await db.create_part("p1", "site", str(root))
    cfg = root / "routes.php"
    cfg.write_text("<?php // routes\n", encoding="utf-8")
    app_dir = str(tmp_path / "app")
    store = OrientationStore(app_dir)
    store.save(Orientation(part="site", path_prefixes=[{"files": "routes.php", "prefix": "/api"}],
                           evidence=[Evidence(path="routes.php", sha=sha_of(str(cfg)))],
                           source="derived", complete=False))
    result = {"edges": [], "unchecked": {}, "skipped": [], "parts": ["site"], "counts": {},
              "oriented": []}

    lengths = []
    for turn in range(3):
        cfg.write_text(cfg.read_text(encoding="utf-8") + f"// edit {turn}\n", encoding="utf-8")
        await maybe_diagnose(db, _Engine(), "p1", result, project_dir_path=app_dir)
        kept = store.get("site")
        assert kept is not None and kept.complete is True       # it IS re-verified, as round 1 said
        assert kept.evidence == [Evidence(path="routes.php", sha=sha_of(str(cfg)))]
        lengths.append(len(kept.note))

    assert kept.note.count(REVERIFIED_NOTE) == 1, "one sentence, however many times it was re-checked"
    assert len(set(lengths)) == 1, f"the note grew across scans: {lengths}"


async def _three_parts(db, tmp_path):
    """core produces GET /health; gateway consumes it from `legacy/` with a bare relative fetch, so
    "http" is in the scan's GLOBAL matched set from turn one; worker produces POST /tasks that
    nothing calls. Because `unexplained_signals` gates at KIND level across the whole solution,
    worker's own never-matched producer is SUPPRESSED while core+gateway match — so worker starts
    with no signals at all. Excluding gateway's `legacy/` later unmatches core+gateway, "http"
    leaves the global set, and worker's signal appears without anything in worker moving.

    The same shape as `test_a_neighbours_claim_can_reopen_a_part_with_no_orientation_of_its_own` in
    test_diagnose_dispatch.py, which pins this bound by calling the gate functions DIRECTLY."""
    code = tmp_path / "code"
    core, gateway, worker = code / "core", code / "gateway", code / "worker"
    for d in (core, gateway / "legacy", worker):
        d.mkdir(parents=True, exist_ok=True)
    (core / "routes.js").write_text(
        "app.get('/health', (req, res) => res.send('ok'));\n", encoding="utf-8")
    (gateway / "legacy" / "client.js").write_text("fetch('/health');\n", encoding="utf-8")
    (worker / "routes.js").write_text(
        "app.post('/tasks', (req, res) => res.send('ok'));\n", encoding="utf-8")
    parts = {"core": str(core), "gateway": str(gateway), "worker": str(worker)}
    ids = {name: await db.create_part("p1", name, root) for name, root in parts.items()}
    return parts, ids


async def test_a_nothing_to_explain_record_reopens_when_the_situation_moves(srv, tmp_path):
    """WHOLE-BRANCH review, IMPORTANT 2, driven through `maybe_diagnose` — the production entry
    point — rather than through the gate functions.

    Tasks 7 and 8 spent a ruling, an implementer correction, a reviewer correction and a fix round
    establishing that a part must reopen when a NEIGHBOUR's claim moves its signals. Both
    bound-pinning tests call `unexplained_signals`/`already_diagnosing` directly, so they passed
    while the production path could not reach the behaviour they pin: the empty-signals branch
    writes `complete=True` with NO EVIDENCE, an evidence-free row can never go stale, gate 1
    short-circuits before gate 2 is ever consulted, and the part is silent for that situation and
    every situation after it.

    The severity is not the silence — under-reporting is accepted throughout this feature. It is
    that the durable record the OrientationCard renders goes on asserting "Nothing here needed
    explaining" about a part the scan now has a signal for, and this branch shipped no reset and no
    orientation DELETE, so nothing revised it.

    Measured before the fix, at turn 2: `is_unexplained(worker)` False, `started` [], and the record
    still reading "Nothing here needed explaining: …" while the scan reported "1 http producer(s)
    declared in worker, and no http seam matched anywhere in the solution"."""
    from glyph.improve.diagnose import EMPTY_NOTE, maybe_diagnose, unexplained_signals
    from glyph.improve.integration_scan import scan
    from glyph.knowledge.orientation import OrientationStore
    from glyph.tools.save_orientation import SaveOrientationArgs, SaveOrientationTool
    server, db, _tmp = srv
    parts, ids = await _three_parts(db, tmp_path)
    app_dir = str(tmp_path / "app")
    store = OrientationStore(app_dir)

    # Turn 1: nothing is unexplained anywhere, so no model time is spent and each part gets the
    # free "nothing here needed explaining" record.
    scan1 = scan(dict(parts))
    assert unexplained_signals(scan1, "worker") == []
    assert await maybe_diagnose(db, _Engine(), "p1", scan1, project_dir_path=app_dir) == []
    row1 = store.get("worker")
    assert row1 is not None and row1.complete is True and row1.evidence == []
    assert row1.note == EMPTY_NOTE

    # A claim recorded against GATEWAY — not worker, which nobody has looked at.
    tool = SaveOrientationTool()
    tool.project_dir, tool.project_id = app_dir, "p1"
    tool.part, tool.root, tool.parts = "gateway", parts["gateway"], dict(parts)
    assert (await tool.run(SaveOrientationArgs(claim="build_dir", value="legacy",
                                               evidence=["legacy/client.js"], complete=True)))["ok"]

    # Turn 2: worker's signal has appeared, purely because of gateway's claim.
    scan2 = scan(dict(parts), orientation=store.load())
    signals2 = unexplained_signals(scan2, "worker")
    assert any("worker" in s and "http" in s for s in signals2), signals2

    started = await maybe_diagnose(db, _Engine(), "p1", scan2, project_dir_path=app_dir)

    assert "worker" in started, (
        "the situation moved and the record still says nothing needed explaining — the reopen "
        "property Tasks 7 and 8 pinned is unreachable from the production entry point")
    reopened = store.get("worker")
    assert reopened is None or reopened.note != EMPTY_NOTE, (
        "the durable record must stop asserting the opposite of what the scan now shows")


async def test_a_reopened_record_does_not_relaunch_a_run_that_wrote_nothing(srv, tmp_path):
    """The other end of IMPORTANT 2, and the reason the fix removes the record rather than merely
    re-dating it: the SPENT guard in `already_diagnosing` — a finished run for this exact situation
    that wrote no orientation at all — is gated on `has_orientation` being False. A row left in
    place keeps it True and switches that guard off, so a run that concluded nothing would be
    relaunched on every Scan press for as long as the situation stood.

    Turn 3 here presses Scan again with nothing whatever changed after a run that wrote nothing. It
    must not spend a second run."""
    from glyph.improve.diagnose import DIAGNOSE_KIND, maybe_diagnose
    from glyph.improve.integration_scan import scan
    from glyph.knowledge.orientation import OrientationStore
    from glyph.tools.save_orientation import SaveOrientationArgs, SaveOrientationTool
    server, db, _tmp = srv
    parts, ids = await _three_parts(db, tmp_path)
    app_dir = str(tmp_path / "app")
    store = OrientationStore(app_dir)

    await maybe_diagnose(db, _Engine(), "p1", scan(dict(parts)), project_dir_path=app_dir)
    tool = SaveOrientationTool()
    tool.project_dir, tool.project_id = app_dir, "p1"
    tool.part, tool.root, tool.parts = "gateway", parts["gateway"], dict(parts)
    await tool.run(SaveOrientationArgs(claim="build_dir", value="legacy",
                                       evidence=["legacy/client.js"], complete=True))

    scan2 = scan(dict(parts), orientation=store.load())
    assert "worker" in await maybe_diagnose(db, _Engine(), "p1", scan2, project_dir_path=app_dir)

    # That run finishes having written no orientation at all — the case the SPENT guard exists for.
    for s in await db.list_sessions("p1"):
        if s.get("kind") == DIAGNOSE_KIND:
            await db.set_session_status(s["id"], "done")
    assert store.get("worker") is None                  # it really wrote nothing

    # Turn 3: press Scan again. Nothing has changed since.
    scan3 = scan(dict(parts), orientation=store.load())
    started3 = await maybe_diagnose(db, _Engine(), "p1", scan3, project_dir_path=app_dir)

    assert "worker" not in started3, (
        "an unchanged situation relaunched a run that already concluded nothing — the SPENT guard "
        "is switched off whenever a row is left behind for the part")
