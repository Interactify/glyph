from glyph.improve.integration_scan import scan, proposals
from tests.backend.multirepo_fixture import build_multirepo


def _edge(result, kind, canonical):
    return next(e for e in result["edges"] if e["kind"] == kind and e["canonical"] == canonical)


def test_matched_edges_carry_both_ends(tmp_path):
    parts = build_multirepo(tmp_path)
    result = scan(parts, artisan=lambda root: None)

    listing = _edge(result, "http", "/api/jobs")
    assert listing["state"] == "matched"
    assert {p["part"] for p in listing["producers"]} == {"backend"}
    assert {c["part"] for c in listing["consumers"]} == {"website"}
    # the backend routes came from a file parse, so the edge is medium, not high
    assert listing["confidence"] == "medium"

    event = _edge(result, "event", "render:progress")
    # BEHAVIOUR CHANGED, not the test: event sites are regex-derived, so parsed is False and the
    # edge is medium. It used to read `high` — the whole confidence:high population of the system
    # came from event edges claiming a parser they never used, while identical evidence on the
    # Laravel and TS sides correctly reported False. `high` is now rare and true.
    assert event["state"] == "matched" and event["confidence"] == "medium"

    column = _edge(result, "table", "jobs.status")
    assert column["state"] == "matched"


def test_dead_surface_and_dead_calls_are_reported(tmp_path):
    parts = build_multirepo(tmp_path)
    result = scan(parts, artisan=lambda root: None)
    assert _edge(result, "http", "/api/unused")["state"] == "unused-producer"
    assert _edge(result, "http", "/api/jobs/{}/report")["state"] == "orphan-consumer"


def test_unscannable_languages_are_reported_not_ignored(tmp_path):
    parts = build_multirepo(tmp_path)
    result = scan(parts, artisan=lambda root: None)
    assert "worker/render.rs" in result["unchecked"][".rs"]


def test_proposals_are_advisory_only(tmp_path):
    parts = build_multirepo(tmp_path)
    props = proposals(scan(parts, artisan=lambda root: None))
    assert props and all(p.tier == "advisory" for p in props)
    assert all(p.category == "integration" for p in props)
    titles = " ".join(p.title for p in props)
    # BEHAVIOUR CHANGED, not the test: this used to assert "/api/unused" — the unused-producer
    # direction — which is no longer a finding at all. See
    # `test_an_unused_producer_is_never_a_finding`. The orphan-consumer direction is what remains,
    # and it is the one with an actual defect behind it: something calls this and nothing serves it.
    assert "/api/jobs/{}/report" in titles


def test_proposals_carry_a_dedup_identity_proposal_store_can_use(tmp_path):
    """ProposalStore.replace_for_categories dedups on source["tool"/"rule_id"/"file"/"line"]; a
    Proposal that leaves none of those set collapses onto the same key as every other one in its
    category. Each proposal here must be distinguishable, and that identity must be stable — the
    same edge produces the same rule_id run to run, so a dismissal actually sticks."""
    parts = build_multirepo(tmp_path)
    result = scan(parts, artisan=lambda root: None)
    props = proposals(result)
    assert props
    assert all(p.source.get("rule_id") == p.id for p in props)
    assert len({p.source["rule_id"] for p in props}) == len(props)
    # deterministic across runs, not just within one
    again = proposals(scan(parts, artisan=lambda root: None))
    assert {p.id for p in props} == {p.id for p in again}


def test_literal_backstop_does_not_duplicate_a_resolved_seam(tmp_path):
    parts = build_multirepo(tmp_path)
    result = scan(parts, artisan=lambda root: None)
    matched_non_literal = {e["canonical"] for e in result["edges"]
                            if e["kind"] != "literal" and e["state"] == "matched"}
    literal_canonicals = {e["canonical"] for e in result["edges"] if e["kind"] == "literal"}
    # render:progress and render:done are each already a matched `event` edge — the literal
    # backstop re-finding the same token adds nothing and must not surface as a second edge.
    assert not (literal_canonicals & matched_non_literal)
    # render_complete is the genuine backstop catch: no other extractor recovers it, so it must
    # survive the exclusion.
    assert "render_complete" in literal_canonicals


def test_a_file_too_large_to_read_is_reported_as_a_blind_spot(tmp_path):
    """A skipped file used to produce neither evidence NOR a gap: `unchecked` only covers extensions
    with no extractor at all, so an oversized .py/.ts/.php simply vanished. Every call into it then
    became an orphan-consumer whose proposal claimed "no producer was recovered in any part" — about
    a file nobody opened. Spec §8.8 promises a visible gap; this is the other half of it."""
    parts = build_multirepo(tmp_path)
    big = parts["backend"] / "routes" / "generated.php"
    big.write_text("<?php\n// " + ("x" * 250_000) + "\n", encoding="utf-8")
    huge_ts = parts["website"] / "src" / "bundle.ts"
    huge_ts.write_text("// " + ("y" * 250_000) + "\n", encoding="utf-8")

    result = scan(parts, artisan=lambda root: None)
    reported = {(s["part"], s["file"]) for s in result["skipped"]}
    assert ("website", "src/bundle.ts") in reported
    from glyph.knowledge.integrations import SKIP_REASONS
    assert all(s["reason"] in SKIP_REASONS for s in result["skipped"])
    size_skips = [s for s in result["skipped"] if s["reason"] == "size"]
    assert size_skips and all("limit" in s["detail"] for s in size_skips)
    assert result["counts"]["skipped"] == len(result["skipped"])
    # and it is reported ONCE, not once per extractor that wanted the same file
    assert len(reported) == len(result["skipped"])


def test_an_orphan_consumer_proposal_admits_the_scan_went_blind(tmp_path):
    """"…and no producer was recovered in any part." is false when a file was never read. The
    rationale has to carry the caveat whenever the scan skipped anything."""
    parts = build_multirepo(tmp_path)
    clean = proposals(scan(parts, artisan=lambda root: None))
    orphan = next(p for p in clean if "used but nothing was found" in p.title)
    assert "could not read" not in orphan.rationale       # nothing was skipped: no caveat

    (parts["website"] / "src" / "bundle.ts").write_text(
        "// " + ("y" * 250_000) + "\n", encoding="utf-8")
    blind = proposals(scan(parts, artisan=lambda root: None))
    orphan = next(p for p in blind if "used but nothing was found" in p.title)
    assert "could not read" in orphan.rationale


def test_an_unparseable_python_file_is_reported_not_swallowed(tmp_path):
    parts = build_multirepo(tmp_path)
    (parts["worker"] / "broken.py").write_text("def f(:\n", encoding="utf-8")
    result = scan(parts, artisan=lambda root: None)
    assert any(s["file"] == "broken.py" and s["reason"] == "syntax" for s in result["skipped"])


def test_an_axios_config_object_call_is_reported_as_a_missing_extractor(tmp_path):
    """axios({ url, method }) is named in spec §8.2 and matched by nothing. Reporting it as a gap is
    the difference between "we looked and found no call" and "we cannot read this shape"."""
    parts = build_multirepo(tmp_path)
    (parts["website"] / "src" / "raw.ts").write_text(
        "axios({ url: '/api/jobs', method: 'POST' })\n", encoding="utf-8")
    result = scan(parts, artisan=lambda root: None)
    gap = next(s for s in result["skipped"] if s["reason"] == "no-extractor-for-construct")
    assert gap["file"] == "src/raw.ts" and gap["line"] == 1 and "axios(" in gap["detail"]


def test_a_vue_single_file_component_is_scanned_for_http_calls(tmp_path):
    """extract_events already read .vue/.svelte; extract_http did not, so a Vue front end's HTTP
    calls were invisible AND unreported — the worst of both directions."""
    parts = build_multirepo(tmp_path)
    (parts["website"] / "src" / "Jobs.vue").write_text(
        "<script setup>\nfetch('/api/jobs')\n</script>\n<template><div/></template>\n",
        encoding="utf-8")
    result = scan(parts, artisan=lambda root: None)
    listing = _edge(result, "http", "/api/jobs")
    assert any(c["file"] == "src/Jobs.vue" for c in listing["consumers"])


def test_test_files_are_not_production_evidence(tmp_path):
    """An Express mock in a test file registered as a real HTTP producer, and a source/test pair
    sharing a string became a cross-repo literal seam."""
    parts = build_multirepo(tmp_path)
    (parts["relay"] / "__tests__").mkdir(parents=True)
    (parts["relay"] / "__tests__" / "api.test.js").write_text(
        "app.get('/api/jobs', (req, res) => res.json({}))\n"
        "io.emit('render:fake', {})\n", encoding="utf-8")
    result = scan(parts, artisan=lambda root: None)
    listing = _edge(result, "http", "/api/jobs")
    assert {p["part"] for p in listing["producers"]} == {"backend"}   # not the relay's test mock
    assert not [e for e in result["edges"] if e["canonical"] == "render:fake"]


def test_high_confidence_needs_a_real_parser_at_both_ends(tmp_path):
    """`parsed` means an AST or the application's own answer. The fixture's event edges used to be
    the entire confidence:high population on regex evidence; now the only way to reach `high` is
    real parses on both sides — here `php artisan route:list` (the app's own answer) meeting a
    Python client call read from the AST."""
    parts = build_multirepo(tmp_path)
    regex_only = scan(parts, artisan=lambda root: None)
    assert regex_only["counts"].get("confidence:high", 0) == 0

    artisan = ('[{"method": "POST", "uri": "api/jobs/{job}/report", "action": "JobController@report"}]')
    parsed_both = scan(parts, artisan=lambda root: artisan if (root / "routes").is_dir() else None)
    edge = _edge(parsed_both, "http", "/api/jobs/{}/report")
    assert edge["state"] == "matched" and edge["confidence"] == "high"
    assert all(s["parsed"] for s in [*edge["producers"], *edge["consumers"]])


def test_one_extractor_failing_costs_its_own_evidence_not_the_whole_scan(tmp_path, monkeypatch):
    """A crash in one extractor used to propagate out of scan() and turn the endpoint into a 500,
    discarding four working extractors' results. It is now a reported blind spot — reported, because
    a part whose extractor died otherwise looks exactly like a part with nothing to find."""
    from glyph.improve import extract_events, integration_scan
    parts = build_multirepo(tmp_path)

    def explode(part, root, **kw):
        raise RuntimeError("regex compiled wrong")
    monkeypatch.setattr(extract_events, "extract", explode)

    result = integration_scan.scan(parts, artisan=lambda root: None)
    assert _edge(result, "http", "/api/jobs")["state"] == "matched"      # the rest survived
    errors = [s for s in result["skipped"] if s["reason"] == "extractor-error"]
    assert len(errors) == len(parts)
    assert all("extract_events raised RuntimeError" in s["detail"] for s in errors)


def test_build_dirs_dict_shape_reaches_every_extractor_through_scan(tmp_path):
    """scan() takes build_dirs keyed by PART NAME and must slice it into each extractor's own list
    (or hand the whole dict to extract_literal) so the exclusion actually reaches the result — not
    just get accepted and silently dropped. "A list passed where a dict is expected skips nothing
    and reports no error" is the exact failure this pins against, end to end rather than trusting
    is_skipped()'s own unit tests to prove the wiring too."""
    parts = build_multirepo(tmp_path)
    (parts["website"] / "public" / "js").mkdir(parents=True)
    (parts["website"] / "public" / "js" / "vendor.js").write_text(
        "app.get('/api/vendor-widget', (req, res) => res.json({}))\n", encoding="utf-8")

    without = scan(parts, artisan=lambda root: None)
    assert _edge(without, "http", "/api/vendor-widget")["state"] == "unused-producer"

    with_build_dirs = scan(parts, artisan=lambda root: None,
                            build_dirs={"website": ["public/js"]})
    assert not [e for e in with_build_dirs["edges"] if e["canonical"] == "/api/vendor-widget"]



def test_an_unused_producer_is_never_a_finding(tmp_path):
    """A part exposing something no OTHER part consumes is not a defect, and reporting it as one
    was actively dangerous.

    Glyph sees only the repositories it was handed. A route's real consumers are routinely outside
    them: a mobile app, a customer's integration, a cron job, or a browser running compiled bundles
    this very scan skipped for size. On one real four-repo solution this produced 432 findings, each
    carrying "Confirm it is dead and remove it" at `est_risk="low"` — and the owner of the code
    confirmed that many of the named surfaces are live.

    Worse, the rationale asserted "no other part was found to use it" with no mention that 25 files
    went unread, while the orphan-consumer branch beside it did carry that caveat. The evidence for
    the claim was weaker than the claim.

    The edge is still observed and still in the map as inventory. It just stops being a task."""
    parts = build_multirepo(tmp_path)
    result = scan(parts, artisan=lambda root: None)
    # Still OBSERVED — this removes a to-do, not evidence.
    assert _edge(result, "http", "/api/unused")["state"] == "unused-producer"
    titles = " ".join(p.title for p in proposals(result))
    assert "/api/unused" not in titles
    assert "Nothing consumes" not in titles
    # The genuinely suspicious direction survives: something calls it and nothing serves it.
    assert "/api/jobs/{}/report" in titles


def test_a_call_to_somebody_elses_host_is_not_a_missing_producer():
    """When no orientation names a part's own hosts, `extract_http` keeps its pre-orientation
    reading and embeds the host in the path — `https://valuebase.io/api/preroll` becomes the
    canonical `/valuebase.io/api/preroll`.

    A canonical shaped like that can never match a producer: producers are internal route paths, and
    none of them begins with somebody's domain. So the edge is guaranteed to land in
    orphan-consumer, and "used but nothing was found to serve it" is trivially true and says
    nothing. On a real solution every single one of these — 5 of the 18 surviving findings, 0 of
    them ever matched — pointed at a third-party API the solution simply calls.

    An explicit `external` edge is already excluded above for the same reason. This is the same
    fact arriving without an orientation to label it."""
    result = {"skipped": [], "edges": [
        {"kind": "http", "method": "GET", "canonical": "/valuebase.io/api/preroll",
         "state": "orphan-consumer", "confidence": "low", "producers": [],
         "consumers": [{"part": "render", "file": "src/a.js", "line": 3}]},
        {"kind": "http", "method": "GET", "canonical": "/api/jobs/{}",
         "state": "orphan-consumer", "confidence": "low", "producers": [],
         "consumers": [{"part": "render", "file": "src/b.js", "line": 9}]},
    ]}
    titles = " ".join(p.title for p in proposals(result))
    assert "valuebase.io" not in titles
    # A genuine internal path in the same state is still reported — this narrows nothing else.
    assert "/api/jobs/{}" in titles


def test_a_proposal_records_which_repository_it_is_about():
    """`dispatch_fix_run` branches and commits in the PROJECT's root, and a proposal carried no
    record of which repository it concerned. On a real four-repo solution 10 of 12 proposals were
    about a part that was not the project root — pressing Fix would have branched in the API and
    hunted for code living in the render node.

    A seam proposal is about the end that has the problem: an orphan consumer is a call with no
    server, so it belongs to the CALLER's repository; an unused producer belongs to whoever exposes
    it. Read off the edge, never guessed."""
    result = {"skipped": [], "edges": [
        {"kind": "http", "method": "GET", "canonical": "/api/jobs/{}", "state": "orphan-consumer",
         "confidence": "low", "producers": [],
         "consumers": [{"part": "render-node", "file": "src/a.js", "line": 3}]},
    ]}
    props = proposals(result)
    assert len(props) == 1
    assert props[0].part == "render-node"

    # Round-trips, and a proposal stored before the field existed loads as "" rather than exploding.
    from glyph.knowledge.improve import Proposal
    assert Proposal.from_dict(props[0].to_dict()).part == "render-node"
    old = {"id": "x", "category": "bugfix", "area": "a", "title": "t", "rationale": "r",
           "planned_change": "c", "tier": "advisory", "source": {}, "est_risk": "low",
           "status": "proposed"}
    assert Proposal.from_dict(old).part == ""
