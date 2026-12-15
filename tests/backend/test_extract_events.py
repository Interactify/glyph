from glyph.improve.extract_events import extract
from tests.backend.multirepo_fixture import build_multirepo


def test_emit_sites_are_producers(tmp_path):
    parts = build_multirepo(tmp_path)
    sites = extract("relay", parts["relay"])
    assert {(s.role, s.canonical) for s in sites} == {
        ("produces", "render:progress"), ("produces", "render:done")}
    # regex-derived, so parsed is False: `parsed` means an AST or the application's own answer.
    # These sites used to claim True and were the entire confidence:high population of the system.
    assert all(s.kind == "event" and s.parsed is False for s in sites)


def test_on_sites_are_consumers_with_file_and_line_evidence(tmp_path):
    """Renamed: it asserted no payload keys — `fields` is untouched by this extractor. What it does
    check is the role and the evidence link, so the name now says that."""
    parts = build_multirepo(tmp_path)
    sites = extract("website", parts["website"])
    assert {(s.role, s.canonical) for s in sites} == {
        ("consumes", "render:progress"), ("consumes", "render:done")}
    site = next(s for s in sites if s.canonical == "render:progress")
    assert site.file == "src/live.ts" and site.line > 0


def test_ignores_lifecycle_events(tmp_path):
    root = tmp_path / "app"
    root.mkdir()
    (root / "s.js").write_text("socket.on('connect', f)\nsocket.on('job:new', f)\n", encoding="utf-8")
    assert [s.canonical for s in extract("app", root)] == ["job:new"]


def test_ignores_res_send(tmp_path):
    """res.send('OK') is HTTP, not an event."""
    root = tmp_path / "app"
    root.mkdir()
    (root / "handler.js").write_text("res.send('OK')\n", encoding="utf-8")
    assert extract("app", root) == []


def test_ignores_process_on(tmp_path):
    """process.on('SIGTERM') is a lifecycle event, not a product event."""
    root = tmp_path / "app"
    root.mkdir()
    (root / "server.js").write_text("process.on('SIGTERM', shutdown)\n", encoding="utf-8")
    assert extract("app", root) == []


def test_ignores_stream_on(tmp_path):
    """stream.on('data') is a stream event, not a product event."""
    root = tmp_path / "app"
    root.mkdir()
    (root / "reader.js").write_text("stream.on('data', handle)\n", encoding="utf-8")
    assert extract("app", root) == []


def test_socket_prefixed_receiver_accepted(tmp_path):
    """Identifiers ending in socket/io/etc are accepted."""
    root = tmp_path / "app"
    root.mkdir()
    (root / "code.js").write_text("jobSocket.on('job:done', f)\npubsubClient.emit('alert', d)\n",
                                  encoding="utf-8")
    sites = extract("app", root)
    assert {(s.role, s.canonical) for s in sites} == {
        ("consumes", "job:done"), ("produces", "alert")}


def test_socket_this_property_accepted(tmp_path):
    """Receivers like this.socket are accepted."""
    root = tmp_path / "app"
    root.mkdir()
    (root / "code.js").write_text("this.socket.on('status:update', f)\n", encoding="utf-8")
    sites = extract("app", root)
    assert len(sites) == 1
    assert sites[0].canonical == "status:update" and sites[0].role == "consumes"


def test_socket_send_is_producer(tmp_path):
    """socket.send() emits, not listens."""
    root = tmp_path / "app"
    root.mkdir()
    (root / "code.js").write_text("socket.send('render:queued', payload)\n", encoding="utf-8")
    sites = extract("app", root)
    assert len(sites) == 1
    assert sites[0].canonical == "render:queued" and sites[0].role == "produces"


def test_two_letter_receiver_word_boundary_required(tmp_path):
    """Short receivers like 'io' and 'ws' require word boundaries to prevent false matches."""
    root = tmp_path / "app"
    root.mkdir()
    # radio, audio, news, flows are false positives without word boundary checking
    (root / "false.js").write_text(
        "radio.on('change', f)\n"
        "audio.on('ended', f)\n"
        "news.on('update', f)\n"
        "flows.send('go', y)\n",
        encoding="utf-8"
    )
    assert extract("app", root) == []


def test_prefixed_two_letter_receiver_with_boundary(tmp_path):
    """Receivers ending in io/ws with proper boundaries are accepted."""
    root = tmp_path / "app"
    root.mkdir()
    (root / "code.js").write_text(
        "jobSocket.on('job:done', f)\n"
        "job_ws.send('sync:start', d)\n",
        encoding="utf-8"
    )
    sites = extract("app", root)
    assert {(s.role, s.canonical) for s in sites} == {
        ("consumes", "job:done"), ("produces", "sync:start")}


def test_a_member_expression_receiver_is_recognised_by_its_last_segment(tmp_path):
    """`this.socket.on(...)` reaches _is_socket_receiver as 'socket' — the regexes capture a single
    identifier and their lookbehind lets a preceding '.' through — so it passes on the exact match.
    The suffix branch never sees a dot, which is why it only has to know camelCase and underscores.
    """
    from glyph.improve.extract_events import _is_socket_receiver
    root = tmp_path / "app"
    root.mkdir()
    (root / "s.js").write_text(
        "this.socket.on('job:new', f)\n"
        "jobSocket.on('job:done', f)\n"
        "job_ws.on('job:failed', f)\n"
        "radio.on('song:next', f)\n"           # 'radio' ends in 'io' but is not socket-like
        "audio.on('track:end', f)\n"
        "flows.on('step:done', f)\n", encoding="utf-8")
    assert {s.canonical for s in extract("app", root)} == {"job:new", "job:done", "job:failed"}
    assert _is_socket_receiver("socket") and not _is_socket_receiver("radio")
