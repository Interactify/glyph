"""The gap list: what Glyph could not do, recorded by code in general terms."""
import argparse
import inspect
import re

import httpx
import pytest

from glyph import cli
from glyph.knowledge.gaps import KINDS, GapStore, gap_id


def test_a_gap_sentence_comes_only_from_its_kind(tmp_path):
    params = set(inspect.signature(GapStore.record).parameters)
    assert params == {"self", "kind", "part", "subject", "evidence", "source"}
    assert not any(p in params for p in ("sentence", "text", "message", "summary", "why"))
    store = GapStore(tmp_path)
    g = store.record("part_would_not_start", part="worker", subject="worker/worker",
                     evidence="licence server not reachable")
    assert g.sentence == KINDS["part_would_not_start"].format(part="worker", subject="worker/worker")
    assert g.id == gap_id("part_would_not_start", "worker", "worker/worker")
    # read back from disk, the sentence is re-rendered from the template, never trusted as text
    raw = (tmp_path / "gaps.json").read_text().replace(g.sentence, "anything a model wrote")
    (tmp_path / "gaps.json").write_text(raw)
    assert store.open()[0].sentence == g.sentence


def test_recording_twice_counts_not_duplicates(tmp_path):
    store = GapStore(tmp_path)
    store.record("no_address", part="api", evidence="first")
    g = store.record("no_address", part="api", evidence="second")
    rows = store.all()
    assert len(rows) == 1 and g.times == 2 and rows[0].times == 2
    assert rows[0].evidence == "second"
    assert rows[0].first_seen <= rows[0].last_seen
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", rows[0].last_seen)


def test_evidence_is_capped_and_keeps_the_tail(tmp_path):
    store = GapStore(tmp_path)
    text = "\n".join(f"line {i}" for i in range(500)) + "\nFATAL: the real reason"
    g = store.record("part_would_not_start", part="w", subject="w", evidence=text)
    assert len(g.evidence) <= 600 and g.evidence.endswith("FATAL: the real reason")


def test_resolving_keeps_the_row_and_a_repeat_reopens_it(tmp_path):
    store = GapStore(tmp_path)
    store.record("seam_untested", subject="GET /api/jobs")
    assert store.resolve("seam_untested", subject="GET /api/jobs") is True
    assert store.resolve("seam_untested", subject="GET /api/jobs") is False    # nothing open
    assert store.open() == []
    rows = store.all()
    assert len(rows) == 1 and rows[0].resolved_at
    g = store.record("seam_untested", subject="GET /api/jobs")
    assert g.resolved_at == "" and g.times == 2
    assert [x.id for x in store.open()] == [g.id]
    assert store.resolve("no_address", part="nobody") is False


def test_an_unknown_kind_is_refused(tmp_path):
    with pytest.raises(ValueError):
        GapStore(tmp_path).record("the model felt like it", part="x")
    assert not (tmp_path / "gaps.json").exists()


def test_a_corrupt_file_is_kept_aside_not_lost(tmp_path):
    store = GapStore(tmp_path)
    (tmp_path / "gaps.json").write_text("{not json")
    assert store.all() == []
    assert (tmp_path / "gaps.json.bak").read_text() == "{not json"
    store.record("no_address", part="api")
    (tmp_path / "gaps.json").write_text("[1, 2]")
    assert store.open() == []
    assert (tmp_path / "gaps.json.bak.1").read_text() == "[1, 2]"
    assert (tmp_path / "gaps.json.bak").read_text() == "{not json"


def test_no_template_names_a_product_or_a_tool():
    banned = ("Acme", "After Effects", "render", "Laravel", "npm", "Godot", "Docker",
              "pytest")
    for kind, template in KINDS.items():
        fields = set(re.findall(r"{(\w*)}", template))
        assert fields <= {"part", "subject"}, kind
        for word in banned:
            assert word.lower() not in template.lower(), (kind, word)


def test_a_change_is_announced(tmp_path):
    seen = []
    store = GapStore(tmp_path, on_change=lambda: seen.append(1))
    store.record("no_address", part="api")
    store.resolve("no_address", part="api")
    store.resolve("no_address", part="api")          # nothing changed — nothing said
    assert len(seen) == 2
    boom = GapStore(tmp_path, on_change=lambda: 1 / 0)
    boom.record("no_address", part="api")            # a broken listener never loses the record
    assert boom.open()


def test_the_gaps_route_lists_open_first_and_hides_resolved():
    from fastapi.testclient import TestClient

    from glyph import server
    with TestClient(server.app) as c:
        pid = c.post("/api/projects", json={"name": "gapsproj"}).json()["id"]
        store = GapStore(server.project_dir(pid))
        store.record("no_address", part="api")
        store.record("seam_untested", subject="GET /api/jobs")
        store.resolve("seam_untested", subject="GET /api/jobs")
        res = c.get(f"/api/projects/{pid}/gaps").json()
        assert res["ok"] is True
        assert [g["kind"] for g in res["open"]] == ["no_address"]
        assert res["resolved"] == []
        res = c.get(f"/api/projects/{pid}/gaps?all=true").json()
        assert [g["kind"] for g in res["resolved"]] == ["seam_untested"]
        assert res["open"][0]["sentence"] == KINDS["no_address"].format(part="api", subject="")


def _stub_client(monkeypatch, handler):
    monkeypatch.setattr(cli, "server_up", lambda: True)
    monkeypatch.setattr(cli, "_client",
                        lambda: httpx.Client(base_url=cli.BASE, transport=httpx.MockTransport(handler)))


def _row(kind, part="", subject="", *, times=1, last="2026-09-25T10:11:12Z", evidence="",
         resolved=""):
    return {"id": gap_id(kind, part, subject), "kind": kind, "part": part, "subject": subject,
            "sentence": KINDS[kind].format(part=part, subject=subject), "evidence": evidence,
            "first_seen": last, "last_seen": last, "times": times, "resolved_at": resolved,
            "source": ""}


def test_cli_gaps_prints_one_line_per_gap(monkeypatch, capsys):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["all"] = request.url.params.get("all")
        return httpx.Response(200, json={
            "ok": True,
            "open": [_row("part_would_not_start", "worker", "worker/worker", times=3,
                          evidence="booting\nlicence server not reachable")],
            "resolved": [_row("no_address", "api", resolved="2026-09-25T11:00:00Z")]
            if request.url.params.get("all") == "true" else []})

    _stub_client(monkeypatch, handler)
    cli.cmd_gaps(argparse.Namespace(all=False, project="p1"))
    out = capsys.readouterr().out.splitlines()
    assert seen == {"path": "/api/projects/p1/gaps", "all": "false"}
    assert out[0].startswith("open      Could not start worker (worker/worker)")
    assert "(seen 3×, last 2026-09-25 10:11 UTC)" in out[0]
    assert out[1].strip() == "licence server not reachable"
    assert len(out) == 2

    cli.cmd_gaps(argparse.Namespace(all=True, project="p1"))
    out = capsys.readouterr().out.splitlines()
    assert seen["all"] == "true"
    assert any(line.startswith("resolved  api started but never printed an address") for line in out)


def test_cli_gaps_says_when_there_are_none(monkeypatch, capsys):
    _stub_client(monkeypatch, lambda r: httpx.Response(200, json={"ok": True, "open": [],
                                                                   "resolved": []}))
    cli.cmd_gaps(argparse.Namespace(all=False, project="p1"))
    assert capsys.readouterr().out.strip() == "(no open gaps)"


def test_the_parser_reaches_gaps():
    args = cli.build_parser().parse_args(["gaps", "--all", "--project", "x"])
    assert args.func is cli.cmd_gaps and args.all is True and args.project == "x"
