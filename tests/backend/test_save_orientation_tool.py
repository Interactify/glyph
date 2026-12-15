"""The tool is the whole check. It re-runs the scan itself, so a claim a sub-agent reported still
has to survive the measurement at the moment it is written, and the number that lands in the record
is the one code computed."""
import json

import pytest

from tests.backend.multirepo_fixture import build_multirepo


def _tool(tmp_path, part="backend", broadcast=None):
    from glyph.tools.save_orientation import SaveOrientationTool
    parts = build_multirepo(tmp_path / "code")
    # An unprefixed Laravel route file: the scanner sees `me`, the website calls `/api/me`.
    (parts["backend"] / "routes" / "api.php").write_text(
        "<?php\nRoute::get('me', [MeController::class, 'show']);\n", encoding="utf-8")
    (parts["website"] / "src" / "me.ts").write_text(
        "export const me = () => fetch('/api/me')\n", encoding="utf-8")
    (parts["backend"] / "app" / "Providers").mkdir(parents=True, exist_ok=True)
    (parts["backend"] / "app" / "Providers" / "RouteServiceProvider.php").write_text(
        "<?php\nRoute::prefix('api')->group(base_path('routes/api.php'));\n", encoding="utf-8")
    t = SaveOrientationTool()
    t.project_dir = str(tmp_path / "app")
    t.project_id = "p1"
    t.part = part
    t.root = str(parts[part])
    t.parts = {n: str(p) for n, p in parts.items()}
    t.broadcast = broadcast
    return t, parts


async def test_an_unwired_tool_refuses_rather_than_writing_somewhere(tmp_path):
    from glyph.tools.save_orientation import SaveOrientationArgs, SaveOrientationTool
    res = await SaveOrientationTool().run(SaveOrientationArgs(claim="note", note="hi"))
    assert res["ok"] is False and "not available" in res["error"]


async def test_a_declared_orientation_is_never_overwritten(tmp_path):
    """A human's `source="declared"` row is a decision, not a draft. A run must refuse to touch it
    rather than merge its own claim in and flip the row to `derived` — which would also silently
    reset `complete` to False and put a finished human declaration back into the re-diagnose queue."""
    from glyph.knowledge.orientation import Orientation, OrientationStore
    from glyph.tools.save_orientation import SaveOrientationArgs
    t, _parts = _tool(tmp_path)
    store = OrientationStore(str(tmp_path / "app"))
    store.save(Orientation(part="backend", note="a human wrote this by hand",
                           source="declared", complete=True))
    res = await t.run(SaveOrientationArgs(claim="note", note="the run's own idea", complete=True))
    assert res["ok"] is False and "declared" in res["error"]
    o = store.get("backend")
    assert o.source == "declared" and o.complete is True and o.note == "a human wrote this by hand"


async def test_a_path_prefix_claim_is_written_derived_and_measured(tmp_path):
    from glyph.knowledge.orientation import OrientationStore
    from glyph.tools.save_orientation import SaveOrientationArgs
    t, _parts = _tool(tmp_path)
    res = await t.run(SaveOrientationArgs(
        claim="path_prefix", files="routes/api*.php", prefix="/api",
        evidence=["app/Providers/RouteServiceProvider.php"]))
    assert res["ok"] is True
    assert res["after"]["matched"] > res["before"]["matched"]
    assert res["delta"]["matched"] == res["after"]["matched"] - res["before"]["matched"]
    assert any("/api/me" in s for s in res["newly_matched"])

    o = OrientationStore(str(tmp_path / "app")).get("backend")
    assert o.source == "derived" and o.complete is False
    assert o.path_prefixes == [{"files": "routes/api*.php", "prefix": "/api"}]
    assert o.evidence[0].path == "app/Providers/RouteServiceProvider.php" and o.evidence[0].sha


async def test_the_last_call_marks_it_complete_and_writes_incrementally(tmp_path):
    from glyph.knowledge.orientation import OrientationStore
    from glyph.tools.save_orientation import SaveOrientationArgs
    t, parts = _tool(tmp_path)
    (parts["backend"] / "next.config.mjs").write_text("export default { distDir: 'out' }\n",
                                                      encoding="utf-8")
    await t.run(SaveOrientationArgs(claim="path_prefix", files="routes/api*.php", prefix="/api",
                                    evidence=["app/Providers/RouteServiceProvider.php"]))
    store = OrientationStore(str(tmp_path / "app"))
    assert store.get("backend").complete is False        # kept, mid-run
    await t.run(SaveOrientationArgs(claim="build_dir", value="out",
                                    evidence=["next.config.mjs"], complete=True))
    o = store.get("backend")
    assert o.complete is True and o.build_dirs == ["out"]
    assert o.path_prefixes == [{"files": "routes/api*.php", "prefix": "/api"}]   # not clobbered
    assert [e.path for e in o.evidence] == ["app/Providers/RouteServiceProvider.php",
                                            "next.config.mjs"]


async def test_re_citing_evidence_refreshes_its_hash(tmp_path):
    """Dedup-by-path must not keep the OLD Evidence when the same path is cited again. A part that
    re-verifies a file it already cited, after that file changed, must end up with the FRESH hash —
    otherwise the row is unexplained forever and its part is re-diagnosed on every scan."""
    from glyph.knowledge.orientation import OrientationStore, stale_evidence
    from glyph.tools.save_orientation import SaveOrientationArgs
    t, parts = _tool(tmp_path)
    await t.run(SaveOrientationArgs(claim="path_prefix", files="routes/api*.php", prefix="/api",
                                    evidence=["app/Providers/RouteServiceProvider.php"]))
    # The file changes after the first call cited it...
    (parts["backend"] / "app" / "Providers" / "RouteServiceProvider.php").write_text(
        "<?php\nRoute::prefix('api')->group(base_path('routes/api.php')); // edited\n",
        encoding="utf-8")
    # ...and a later call cites the SAME path again, having re-read it at its new content.
    await t.run(SaveOrientationArgs(claim="note", note="re-checked after the edit",
                                    evidence=["app/Providers/RouteServiceProvider.php"],
                                    complete=True))
    store = OrientationStore(str(tmp_path / "app"))
    o = store.get("backend")
    assert [e.path for e in o.evidence] == ["app/Providers/RouteServiceProvider.php"]
    assert stale_evidence(o, t.root) == []


async def test_evidence_that_cannot_be_read_is_refused_and_the_path_is_reported(tmp_path):
    from glyph.knowledge.orientation import OrientationStore
    from glyph.tools.save_orientation import SaveOrientationArgs
    t, _parts = _tool(tmp_path)
    res = await t.run(SaveOrientationArgs(claim="build_dir", value="out",
                                          evidence=["next.config.mjs"]))
    assert res["ok"] is False and "next.config.mjs" in res["error"]
    assert OrientationStore(str(tmp_path / "app")).get("backend") is None   # nothing written


async def test_a_claim_with_no_file_behind_it_is_refused(tmp_path):
    from glyph.tools.save_orientation import SaveOrientationArgs
    t, _parts = _tool(tmp_path)
    res = await t.run(SaveOrientationArgs(claim="own_host", value="api.example.com"))
    assert res["ok"] is False and "evidence" in res["error"]


async def test_a_quieter_scan_is_called_out_rather_than_read_as_an_improvement(tmp_path):
    """Adding a build_dir takes the skipped count DOWN whether the claim is right or wrong, because
    is_skipped filters before any extractor opens the file. A wrong claim and a correct one have the
    same signature here, so the tool says so instead of letting the number speak."""
    from glyph.tools.save_orientation import SaveOrientationArgs
    t, parts = _tool(tmp_path)
    (parts["backend"] / "next.config.mjs").write_text("export default { distDir: 'out' }\n",
                                                      encoding="utf-8")
    res = await t.run(SaveOrientationArgs(claim="build_dir", value="out",
                                          evidence=["next.config.mjs"]))
    assert res["ok"] is True and res["delta"]["matched"] == 0
    assert "did not make any new seam match" in res["hint"]


async def test_writing_republishes_the_map_so_the_panel_updates_in_place(tmp_path):
    """§1.7. Without this the user presses Scan, the diagnosis works out the /api prefix, and the map
    on screen still says zero matched seams."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.tools.save_orientation import SaveOrientationArgs
    sent: list = []
    t, _parts = _tool(tmp_path, broadcast=sent.append)
    res = await t.run(SaveOrientationArgs(claim="path_prefix", files="routes/api*.php",
                                          prefix="/api",
                                          evidence=["app/Providers/RouteServiceProvider.php"]))
    published = json.loads((tmp_path / "app" / "integrations_scan.json").read_text(encoding="utf-8"))
    assert published["counts"]["matched"] == res["after"]["matched"]
    assert any(p.category == "integration" for p in ProposalStore(str(tmp_path / "app")).load())
    assert {"type": "integrations_updated", "project_id": "p1"} in sent


async def test_the_second_call_reuses_the_first_calls_measurement_as_its_baseline(tmp_path):
    """Only the first call in a run pays for two full walks; after that the previous AFTER is this
    call's BEFORE. Keyed on the orientation file's hash, so a hand-edit in between invalidates it.

    Counts alone cannot prove this: a fresh scan of the same stored orientation is deterministic, so
    `second["before"] == first["after"]` would hold even with the cache ripped out entirely. Count
    the underlying `_scan` calls instead — 3 across two calls (before+after, then after-only) is the
    only thing that actually distinguishes "reused" from "recomputed and happened to match"."""
    from glyph.tools.save_orientation import SaveOrientationArgs
    t, _parts = _tool(tmp_path)
    calls: list[None] = []
    real_scan = t._scan

    def counting_scan(orientation):
        calls.append(None)
        return real_scan(orientation)
    t._scan = counting_scan
    first = await t.run(SaveOrientationArgs(claim="path_prefix", files="routes/api*.php",
                                            prefix="/api",
                                            evidence=["app/Providers/RouteServiceProvider.php"]))
    second = await t.run(SaveOrientationArgs(claim="note", note="checked", complete=True))
    assert second["before"] == first["after"]
    assert second["delta"]["matched"] == 0
    assert len(calls) == 3


async def test_a_hand_edit_between_calls_invalidates_the_cached_baseline(tmp_path):
    """The docstring's claim — "a hand-edit in between invalidates it" — was never exercised. Prove
    it the same way: a hand-edit changes orientation.json's content hash, so the second call must
    pay for its own BEFORE scan (2 more `_scan` calls) rather than reusing the first call's AFTER."""
    from glyph.knowledge.orientation import OrientationStore
    from glyph.tools.save_orientation import SaveOrientationArgs
    t, _parts = _tool(tmp_path)
    calls: list[None] = []
    real_scan = t._scan

    def counting_scan(orientation):
        calls.append(None)
        return real_scan(orientation)
    t._scan = counting_scan
    await t.run(SaveOrientationArgs(claim="path_prefix", files="routes/api*.php", prefix="/api",
                                    evidence=["app/Providers/RouteServiceProvider.php"]))
    assert len(calls) == 2
    store = OrientationStore(str(tmp_path / "app"))
    o = store.get("backend")
    o.note = "hand-edited between calls, bypassing the tool entirely"
    store.save(o)
    await t.run(SaveOrientationArgs(claim="note", note="checked", complete=True))
    assert len(calls) == 4          # before AND after were recomputed — the cache correctly missed


async def test_a_note_needs_no_evidence_so_nothing_here_needed_explaining_is_sayable(tmp_path):
    from glyph.knowledge.orientation import OrientationStore
    from glyph.tools.save_orientation import SaveOrientationArgs
    t, _parts = _tool(tmp_path)
    res = await t.run(SaveOrientationArgs(
        claim="note", note="Routes are already absolute; nothing to prefix.", complete=True))
    assert res["ok"] is True
    o = OrientationStore(str(tmp_path / "app")).get("backend")
    assert o.complete is True and o.source == "derived" and "already absolute" in o.note


async def test_a_reused_instance_does_not_reuse_a_cache_from_a_different_parts_context(tmp_path):
    """The cache is a per-instance attribute, and an engine could plausibly reuse one `Tool` object
    across two different runs. If the second run scopes a different `self.parts` while
    orientation.json happens not to have changed since the first run's last write, the OLD scan
    result must not silently become the new run's BEFORE — a scan over a different set of parts is
    not comparable to one over the old set."""
    from glyph.tools.save_orientation import SaveOrientationArgs
    t, _parts = _tool(tmp_path)
    calls: list[None] = []
    real_scan = t._scan

    def counting_scan(orientation):
        calls.append(None)
        return real_scan(orientation)
    t._scan = counting_scan
    await t.run(SaveOrientationArgs(claim="note", note="run one", complete=True))
    assert len(calls) == 2
    # Same instance, same project_dir, orientation.json untouched since — but a narrower `parts`,
    # as if the engine handed this instance to a follow-up run over a smaller solution.
    t.parts = {"website": t.parts["website"], "backend": t.parts["backend"]}
    await t.run(SaveOrientationArgs(claim="note", note="run two", complete=True))
    assert len(calls) == 4          # both before and after recomputed for the new parts context


async def test_a_reused_instance_does_not_reuse_a_cache_from_a_different_project(tmp_path):
    """Same risk, the other axis: `project_dir` changes but happens to point at an orientation.json
    with the SAME content hash as the one the cache was keyed on (manufactured here by copying the
    file, rather than hoped-for coincidence) — proving the hash alone is not a safe cache key."""
    import shutil

    from glyph.tools.save_orientation import SaveOrientationArgs
    t, _parts = _tool(tmp_path)
    calls: list[None] = []
    real_scan = t._scan

    def counting_scan(orientation):
        calls.append(None)
        return real_scan(orientation)
    t._scan = counting_scan
    await t.run(SaveOrientationArgs(claim="note", note="run one", complete=True))
    assert len(calls) == 2
    other_dir = t.project_dir.rsplit("/", 1)[0] + "/app2"
    import os
    os.makedirs(other_dir, exist_ok=True)
    shutil.copy(os.path.join(t.project_dir, "orientation.json"),
               os.path.join(other_dir, "orientation.json"))
    t.project_dir = other_dir
    await t.run(SaveOrientationArgs(claim="note", note="run two", complete=True))
    assert len(calls) == 4


async def test_the_hint_does_not_advise_an_action_the_tool_has_no_way_to_take(tmp_path):
    """The claim is already written by the time this hint is shown (`store.save` runs before the
    delta is even computed) — there is no `retract` claim value and `OrientationStore.delete` is not
    exposed here, so "keep it only if…" told the model to do something it had no tool for. The hint
    must say what is actually true instead."""
    from glyph.tools.save_orientation import SaveOrientationArgs
    t, parts = _tool(tmp_path)
    (parts["backend"] / "next.config.mjs").write_text("export default { distDir: 'out' }\n",
                                                      encoding="utf-8")
    res = await t.run(SaveOrientationArgs(claim="build_dir", value="out",
                                          evidence=["next.config.mjs"]))
    assert res["ok"] is True and res["delta"]["matched"] == 0
    assert "Keep it only if" not in res["hint"]
    assert "no way to undo" in res["hint"]


async def test_a_refused_write_reaches_the_feed_and_names_the_reason(tmp_path):
    """WHOLE-BRANCH review, IMPORTANT 3. `log()` was the LAST statement of `run`, after every early
    return, so the refusals were visible only to the model.

    That matters more here than it would elsewhere. §1.2 and §1.3 build NO permission gate for this
    kind of run, and the entire argument for not building one is that the user can watch it happen:
    "the answer is the live feed, not a gate". A run working in the background against a repository
    the user owns is exactly the case where the two refusals below are what a watcher would most
    want to see — a human's declared orientation being left alone, and a claim being refused because
    the file behind it could not be read. `tool_call_start` puts the ATTEMPT in the feed; nothing put
    the outcome there, so the feed read as though every attempt had landed.

    They are logged with `kind="refused"` rather than "info": ActivityFeed colours by kind, and a
    refusal rendered identically to progress is the same silence in a different place."""
    from glyph.improve.diagnose import clear_log, log_lines
    from glyph.knowledge.orientation import Orientation, OrientationStore
    from glyph.tools.save_orientation import SaveOrientationArgs

    # 1. the evidence file that could not be read
    t, _parts = _tool(tmp_path)
    clear_log("p1")
    res = await t.run(SaveOrientationArgs(claim="build_dir", value="out",
                                          evidence=["next.config.mjs"]))
    assert res["ok"] is False
    lines = log_lines("p1")
    assert lines, "a refused write left the feed showing only the attempt"
    assert any("next.config.mjs" in ln["text"] for ln in lines), lines
    assert all(ln["kind"] == "refused" for ln in lines), lines

    # 2. the human's declared row, which is never overwritten
    t2, _parts2 = _tool(tmp_path / "second")
    OrientationStore(t2.project_dir).save(Orientation(
        part="backend", note="a human wrote this by hand", source="declared", complete=True))
    clear_log("p1")
    res2 = await t2.run(SaveOrientationArgs(claim="note", note="the run's own idea", complete=True))
    assert res2["ok"] is False
    lines2 = log_lines("p1")
    assert any("declared" in ln["text"] for ln in lines2), lines2
    assert all(ln["kind"] == "refused" for ln in lines2), lines2

    # …and the control: a call that SUCCEEDS is still narrated as progress, not as a refusal.
    t3, _parts3 = _tool(tmp_path / "third")
    clear_log("p1")
    res3 = await t3.run(SaveOrientationArgs(
        claim="path_prefix", files="routes/api*.php", prefix="/api",
        evidence=["app/Providers/RouteServiceProvider.php"]))
    assert res3["ok"] is True
    assert [ln["kind"] for ln in log_lines("p1")] == ["info"]


async def test_a_refusal_is_broadcast_live_rather_than_only_buffered(tmp_path):
    """The feed's only replay is the REST mirror; a watcher already on the panel sees a refusal
    only if it goes out over the socket like every other line."""
    from glyph.improve.diagnose import clear_log
    from glyph.tools.save_orientation import SaveOrientationArgs
    sent: list = []
    t, _parts = _tool(tmp_path, broadcast=sent.append)
    clear_log("p1")
    await t.run(SaveOrientationArgs(claim="own_host", value="api.example.com"))   # no evidence
    progress = [d for d in sent if d.get("type") == "diagnose_progress"]
    assert progress, "a refusal never reached the socket"
    assert progress[-1]["line"]["kind"] == "refused"
    assert "evidence" in progress[-1]["line"]["text"]
