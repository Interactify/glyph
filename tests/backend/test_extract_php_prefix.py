from glyph.improve.extract_php import extract

ROUTES = """<?php
Route::get('rendernode/get-queue/{queueid}', 'RendernodeController@getQueue');
Route::post('rendernode/autorender', 'RendernodeController@auto');
"""
WEB = """<?php
Route::get('login', 'AuthController@show');
"""


def _repo(tmp_path):
    d = tmp_path / "routes"
    d.mkdir(parents=True)
    (d / "api_render_node.php").write_text(ROUTES, encoding="utf-8")
    (d / "web.php").write_text(WEB, encoding="utf-8")
    return tmp_path


def test_without_a_prefix_the_declaration_is_reported_as_written(tmp_path):
    got = {(s.method, s.canonical) for s in extract("api", _repo(tmp_path), artisan=lambda r: None)}
    assert ("GET", "/rendernode/get-queue/{}") in got


def test_the_prefix_is_applied_to_matching_files_only(tmp_path):
    prefixes = [{"files": "routes/api*.php", "prefix": "/api"}]
    got = {(s.method, s.canonical) for s in
           extract("api", _repo(tmp_path), artisan=lambda r: None, path_prefixes=prefixes)}
    # this is the exact seam the measurement found: 0 of 30 matched without it
    assert ("GET", "/api/rendernode/get-queue/{}") in got
    assert ("POST", "/api/rendernode/autorender") in got
    # web.php is not under the api glob, so it keeps its own path
    assert ("GET", "/login") in got
    assert ("GET", "/api/login") not in got


def test_the_unprefixed_form_is_not_also_reported(tmp_path):
    prefixes = [{"files": "routes/api*.php", "prefix": "/api"}]
    got = {s.canonical for s in
           extract("api", _repo(tmp_path), artisan=lambda r: None, path_prefixes=prefixes)}
    # reporting both would let a consumer match the wrong one and call it evidence
    assert "/rendernode/get-queue/{}" not in got


def test_artisan_output_is_left_alone_because_it_is_already_resolved(tmp_path):
    import json
    payload = json.dumps([{"method": "GET", "uri": "api/rendernode/get-queue/{queueid}",
                           "action": "RendernodeController@getQueue"}])
    prefixes = [{"files": "routes/api*.php", "prefix": "/api"}]
    got = {s.canonical for s in
           extract("api", _repo(tmp_path), artisan=lambda r: payload, path_prefixes=prefixes)}
    assert got == {"/api/rendernode/get-queue/{}"}      # not /api/api/...


def test_malformed_rules_are_skipped_and_valid_ones_still_apply(tmp_path):
    # hand-edited orientation.json may contain non-dict entries; they should not crash
    prefixes = [
        "oops",  # malformed: string instead of dict
        {"files": "routes/api*.php", "prefix": "/api"},  # valid rule
        None,  # malformed: None instead of dict
        {"files": "routes/web.php", "prefix": "/web"},  # another valid rule
    ]
    got = {(s.method, s.canonical) for s in
           extract("api", _repo(tmp_path), artisan=lambda r: None, path_prefixes=prefixes)}
    # the valid rules apply, malformed entries are silently skipped
    assert ("GET", "/api/rendernode/get-queue/{}") in got
    assert ("POST", "/api/rendernode/autorender") in got
    assert ("GET", "/web/login") in got


def test_a_prefix_rule_naming_several_files_is_honoured():
    """`files` is documented to the model as "a glob", and a model that reads `RouteServiceProvider`
    naturally answers with the LIST of route files it found there instead of inventing a pattern.
    Nothing rejected that, and `fnmatch(rel, '["routes/api.php", ...]')` silently never matched — so
    the prefix was never applied.

    That one miss corrupted three categories at once on a real solution: 20 producers lost their
    `/api` and became "nothing consumes this", the 20 callers that ask for `/api/...` became "used
    but nothing serves it", and 20 genuine matched seams never appeared at all. The failure is
    silent by construction, which is why it survived: a rule that matches nothing looks exactly like
    a repository that has no prefix.

    Accept what a model actually produces — one glob, a JSON list, or a real list."""
    from glyph.improve.extract_php import _prefix_for

    as_json_list = [{"files": '["routes/api.php", "routes/api_open.php"]', "prefix": "/api"}]
    assert _prefix_for("routes/api.php", as_json_list) == "/api"
    assert _prefix_for("routes/api_open.php", as_json_list) == "/api"
    assert _prefix_for("routes/web.php", as_json_list) == ""

    as_real_list = [{"files": ["routes/api.php", "routes/admin*.php"], "prefix": "/api"}]
    assert _prefix_for("routes/api.php", as_real_list) == "/api"
    assert _prefix_for("routes/admin_v2.php", as_real_list) == "/api"
    assert _prefix_for("routes/web.php", as_real_list) == ""

    # The documented single-glob form keeps working exactly as before.
    as_glob = [{"files": "routes/api*.php", "prefix": "/api"}]
    assert _prefix_for("routes/api_render_node.php", as_glob) == "/api"
    assert _prefix_for("routes/web.php", as_glob) == ""

    # A bare string that merely looks bracketed is not a list, and must not crash or match wildly.
    assert _prefix_for("routes/api.php", [{"files": "[not json", "prefix": "/api"}]) == ""
