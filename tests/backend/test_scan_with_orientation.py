from glyph.improve.integration_scan import proposals, scan
from glyph.knowledge.orientation import Orientation

API = """<?php
Route::get('jobs/{id}', 'JobController@show');
"""
SITE = """
export async function getJob(id) {
  return fetch(`/api/jobs/${id}`).then(r => r.json())
}
"""


def _solution(tmp_path):
    api, site = tmp_path / "api", tmp_path / "site"
    (api / "routes").mkdir(parents=True)
    (api / "routes" / "api.php").write_text(API, encoding="utf-8")
    (site / "src").mkdir(parents=True)
    (site / "src" / "api.ts").write_text(SITE, encoding="utf-8")
    return {"api": api, "site": site}


def test_without_an_orientation_the_halves_do_not_meet(tmp_path):
    result = scan(_solution(tmp_path), artisan=lambda r: None)
    states = {e["canonical"]: e["state"] for e in result["edges"] if e["kind"] == "http"}
    assert states.get("/jobs/{}") == "unused-producer"
    assert states.get("/api/jobs/{}") == "orphan-consumer"
    assert result["oriented"] == []


def test_with_the_prefix_they_match(tmp_path):
    orientation = {"api": Orientation(part="api",
                                      path_prefixes=[{"files": "routes/api*.php", "prefix": "/api"}])}
    result = scan(_solution(tmp_path), artisan=lambda r: None, orientation=orientation)
    matched = [e for e in result["edges"] if e["kind"] == "http" and e["state"] == "matched"]
    assert [e["canonical"] for e in matched] == ["/api/jobs/{}"]
    assert result["oriented"] == ["api"]


def test_a_build_directory_from_the_orientation_is_not_scanned(tmp_path):
    parts = _solution(tmp_path)
    built = parts["site"] / "public" / "js"
    built.mkdir(parents=True)
    (built / "bundle.js").write_text("socket.on('vendor:internal', f)\n", encoding="utf-8")

    loud = scan(parts, artisan=lambda r: None)
    assert any(e["canonical"] == "vendor:internal" for e in loud["edges"])

    orientation = {"site": Orientation(part="site", build_dirs=["public/js"])}
    quiet = scan(parts, artisan=lambda r: None, orientation=orientation)
    assert not any(e["canonical"] == "vendor:internal" for e in quiet["edges"])


# --- Amendment: external edges are real evidence but never a seam of THIS solution, so they must
# not generate a proposal. An external edge is consumer-only by construction (the producer is
# somebody else's server), so it always lands in orphan-consumer state — proposals() used to read
# that as "used, but nothing was found to serve it" for every third-party API call, the exact false
# advisory orientation exists to remove.

SITE_WITH_EXTERNAL_CALL = """
export async function callThirdParty() {
  return fetch('https://thirdparty.example.com/webhook').then(r => r.json())
}
export async function getJob(id) {
  return fetch(`/api/jobs/${id}`).then(r => r.json())
}
"""


def test_external_calls_produce_no_proposal_but_a_genuine_orphan_still_does(tmp_path):
    parts = _solution(tmp_path)
    (parts["site"] / "src" / "api.ts").write_text(SITE_WITH_EXTERNAL_CALL, encoding="utf-8")
    # "api" gets no path_prefixes here, so /jobs/{} vs /api/jobs/{} stays a genuine, unrelated
    # mismatch — the orphan this test also has to prove still gets a proposal.
    orientation = {"site": Orientation(part="site", own_hosts=["myapp.test"])}
    result = scan(parts, artisan=lambda r: None, orientation=orientation)

    external = [e for e in result["edges"] if e["kind"] == "external"]
    assert external and external[0]["canonical"].startswith("thirdparty.example.com")
    assert external[0]["state"] == "orphan-consumer"       # real evidence, stays in the result

    props = proposals(result)
    assert not any(pr.source.get("kind") == "external" for pr in props)
    assert not any("thirdparty.example.com" in pr.title for pr in props)
    # the genuine orphan-consumer (site calling /api/jobs/{} with nothing serving it, since "api"
    # was never given the prefix that would let it match) still gets flagged.
    assert any("/api/jobs/{}" in pr.title for pr in props)


# --- a malformed hand-edited entry costs one rule, not the map -----------------------------------
# orientation.json is hand-edited, so a non-string entry is the expected case. `skip_dirs` called
# .strip("/") on every entry and `_unchecked` calls `is_skipped` OUTSIDE `_guarded`, so
# `build_dirs: [1]` raised AttributeError out of scan() itself and the endpoint answered
# {"ok": false, "error": "the scan failed…"} — the whole solution's map gone over one bad value.
# `own_hosts: [1]` was contained by `_guarded`, but still cost the part its entire HTTP extractor.

def test_a_non_string_build_dir_does_not_take_the_scan_down(tmp_path):
    parts = _solution(tmp_path)
    # A .go file is what drives _unchecked into is_skipped, which is the unguarded call site.
    (parts["site"] / "worker.go").write_text("package main\n", encoding="utf-8")
    orientation = {"site": Orientation(part="site", build_dirs=[1, "public/js"])}

    result = scan(parts, artisan=lambda r: None, orientation=orientation)

    # The map survives whole: the real edges are still there and nothing went blind.
    states = {e["canonical"]: e["state"] for e in result["edges"] if e["kind"] == "http"}
    assert states.get("/api/jobs/{}") == "orphan-consumer"
    assert result["skipped"] == []
    assert result["unchecked"] == {".go": ["site/worker.go"]}
    # and the valid entry beside the bad one still applies — containment, not give-up-at-first-error
    built = parts["site"] / "public" / "js"
    built.mkdir(parents=True)
    (built / "bundle.js").write_text("socket.on('vendor:internal', f)\n", encoding="utf-8")
    quiet = scan(parts, artisan=lambda r: None, orientation=orientation)
    assert not any(e["canonical"] == "vendor:internal" for e in quiet["edges"])


def test_a_non_string_own_host_costs_that_host_not_the_extractor(tmp_path):
    parts = _solution(tmp_path)
    (parts["site"] / "src" / "api.ts").write_text(SITE_WITH_EXTERNAL_CALL, encoding="utf-8")
    orientation = {"site": Orientation(part="site", own_hosts=[1, "myapp.test"])}

    result = scan(parts, artisan=lambda r: None, orientation=orientation)

    assert result["skipped"] == []          # the extractor ran; it did not die on the bad entry
    assert [e["canonical"] for e in result["edges"] if e["kind"] == "external"] == \
        ["thirdparty.example.com/webhook"]


def test_own_hosts_that_normalise_to_nothing_read_as_no_orientation_at_all(tmp_path):
    # An empty set is the claim "nothing here is ours", which would make EVERY absolute URL a third
    # party on the strength of a bad entry. Falling back to the un-oriented reading under-reports
    # instead, which is the acceptable direction.
    parts = _solution(tmp_path)
    (parts["site"] / "src" / "api.ts").write_text(SITE_WITH_EXTERNAL_CALL, encoding="utf-8")
    orientation = {"site": Orientation(part="site", own_hosts=[1, "  "])}

    result = scan(parts, artisan=lambda r: None, orientation=orientation)
    unoriented = scan(parts, artisan=lambda r: None)

    assert not [e for e in result["edges"] if e["kind"] == "external"]
    assert [(e["kind"], e["canonical"], e["state"]) for e in result["edges"]] == \
           [(e["kind"], e["canonical"], e["state"]) for e in unoriented["edges"]]
