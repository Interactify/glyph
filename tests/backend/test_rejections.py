# tests/backend/test_rejections.py
"""A rejection is remembered by its meaning, not its wording (docs/harness.md, "Working on its
own — the one work list"). A proposal's identity used to be an exact hash of its title, so an idea
the person dismissed came back the next night in other words.

The embedder is ALWAYS a fake here: the real one downloads a model on first use."""
import datetime as dt
import re

import numpy as np
from fastapi.testclient import TestClient

import glyph.tools.propose_improvements as pit_mod
from tests.backend.second_check_fakes import confirm_all
from glyph.improve.rejections import proposal_text, similar_rejection
from glyph.knowledge.improve import Proposal, ProposalStore
from glyph.tools.propose_improvements import ProposeImprovementsArgs, ProposeImprovementsTool

_ALL_CATS = {c: "propose" for c in ("bugfix", "security", "dependencies", "performance", "ui",
                                     "ux", "design", "improvement", "research")}


class FakeDB:
    async def list_parts(self, project_id):
        return []

    async def get_improve_config(self, project_id):
        return dict(_ALL_CATS)

    async def get_project(self, project_id):
        return {"id": project_id, "root_dir": ""}

    async def list_sessions(self, project_id):
        return []


class MeaningEmbedder:
    """Maps any text about caching to one direction and anything else to another — so two
    wordings of the caching idea that share almost no words are near in 'meaning'."""

    def __init__(self):
        self.calls: list[list[str]] = []

    def embed(self, texts):
        self.calls.append(list(texts))
        out = []
        for t in texts:
            low = t.lower()
            if "cache" in low or "memoi" in low:
                out.append(np.array([1.0, 0.05, 0.0], dtype=np.float32))
            else:
                out.append(np.array([0.0, 0.1, 1.0], dtype=np.float32))
        return out


class BrokenEmbedder:
    def embed(self, texts):
        raise RuntimeError("model could not be downloaded")


def _dismissed(pid="agent-old", title="Cache the pricing lookups",
               planned_change="Add a cache in front of the pricing service calls.",
               reason="", at="", area="") -> Proposal:
    return Proposal(id=pid, category="performance", area=area, title=title, rationale="slow",
                    planned_change=planned_change, tier="subjective", source={}, est_risk="low",
                    status="dismissed", dismissed_reason=reason, dismissed_at=at)


def _proposed(pid: str) -> Proposal:
    return Proposal.from_dict({**_dismissed(pid=pid).to_dict(), "status": "proposed"})


def _item(**overrides):
    base = dict(part="", area="", category="performance", tier="advisory",
                title="Memoise price computation",
                rationale="Each request recomputes prices; a profile would show it.",
                planned_change="Memoise the result of computing a price per product.")
    base.update(overrides)
    return base


def _tool(tmp_path, monkeypatch, embedder=None):
    monkeypatch.setattr(pit_mod, "_project_dir", lambda pid: str(tmp_path))
    tool = ProposeImprovementsTool()
    tool.checker = confirm_all        # the second check, confirming everything (explicit)
    tool.db = FakeDB()
    tool.project_id = "proj1"
    tool.embedder = embedder
    return tool


# --- the store keeps the reason and the date --------------------------------------------------

def test_dismissing_records_the_date_in_utc(tmp_path):
    store = ProposalStore(str(tmp_path))
    store.save([_proposed("a"), _proposed("b")])

    store.set_status("a", "dismissed")
    store.update("b", status="dismissed", dismissed_reason="not worth it")
    got = {p.id: p for p in store.load()}
    for pid in ("a", "b"):
        stamp = dt.datetime.fromisoformat(got[pid].dismissed_at)
        assert stamp.tzinfo is not None and stamp.utcoffset() == dt.timedelta(0)
        assert abs((dt.datetime.now(dt.timezone.utc) - stamp).total_seconds()) < 60
    assert got["a"].dismissed_reason == ""
    assert got["b"].dismissed_reason == "not worth it"


def test_a_proposal_stored_before_this_change_loads_without_reason_or_date(tmp_path):
    legacy = {"id": "x", "category": "bugfix", "area": "", "title": "t", "rationale": "r",
              "planned_change": "c", "tier": "verifiable", "source": {}, "est_risk": "low",
              "status": "dismissed"}
    p = Proposal.from_dict(legacy)
    assert (p.dismissed_reason, p.dismissed_at) == ("", "")
    d = p.to_dict()
    assert d["dismissed_reason"] == "" and d["dismissed_at"] == ""


def test_the_dismiss_endpoint_keeps_the_reason_and_works_without_a_body(tmp_path, monkeypatch):
    from glyph import server
    monkeypatch.setattr(server, "project_dir", lambda pid: str(tmp_path / pid))
    store = ProposalStore(str(tmp_path / "p1"))
    store.save([_proposed("with"), _proposed("without")])
    c = TestClient(server.app)
    r1 = c.post("/api/projects/p1/improve/proposals/with/dismiss",
                json={"reason": "  we already cache at the edge  "})
    r2 = c.post("/api/projects/p1/improve/proposals/without/dismiss")
    assert r1.status_code == 200 and r1.json()["ok"] is True
    assert r2.status_code == 200 and r2.json()["ok"] is True
    got = {p.id: p for p in store.load()}
    assert got["with"].status == "dismissed"
    assert got["with"].dismissed_reason == "we already cache at the edge"
    assert got["with"].dismissed_at
    assert got["without"].status == "dismissed"
    assert got["without"].dismissed_reason == ""
    assert got["without"].dismissed_at


# --- similar_rejection ------------------------------------------------------------------------

def test_proposal_text_carries_title_change_and_area():
    text = proposal_text("Cache it", "Add a cache.", "pricing/")
    assert "Cache it" in text and "Add a cache." in text and "pricing/" in text
    assert proposal_text("Cache it", "Add a cache.") == proposal_text("Cache it", "Add a cache.", "")


def test_a_reworded_idea_matches_by_meaning():
    old = _dismissed()
    hit = similar_rejection(proposal_text("Memoise price computation",
                                          "Memoise the result of computing a price per product."),
                            [old], embed=MeaningEmbedder().embed)
    assert hit is not None
    p, score, method = hit
    assert p.id == old.id and method == "meaning" and score >= 0.82


def test_an_unrelated_idea_does_not_match():
    assert similar_rejection(proposal_text("Validate the signup email", "Reject malformed addresses."),
                             [_dismissed()], embed=MeaningEmbedder().embed) is None


def test_a_raising_embedder_falls_back_to_words():
    old = _dismissed(title="Cache the pricing service lookups",
                     planned_change="Add a cache in front of the pricing service lookups.")
    hit = similar_rejection(proposal_text("Cache pricing service lookups",
                                          "Put a cache in front of pricing service lookups."),
                            [old], embed=BrokenEmbedder().embed)
    assert hit is not None and hit[2] == "words" and hit[0].id == old.id


def test_no_dismissed_proposals_means_no_match():
    assert similar_rejection("anything at all", [], embed=MeaningEmbedder().embed) is None


def test_dismissed_embeddings_are_cached_between_items():
    emb = MeaningEmbedder()
    cache: dict = {}
    olds = [_dismissed(pid=f"d{i}", title=f"Unrelated thing {i}", planned_change=f"Do {i}.")
            for i in range(5)]
    similar_rejection("first text", olds, embed=emb.embed, cache=cache)
    similar_rejection("second text", olds, embed=emb.embed, cache=cache)
    embedded = [t for call in emb.calls for t in call]
    assert sum(1 for t in embedded if "Unrelated thing" in t) == 5    # once each, not per item


# --- propose_improvements refuses what the person already rejected ------------------------------

async def test_a_reworded_item_is_refused_with_the_date_and_reason(tmp_path, monkeypatch):
    ProposalStore(str(tmp_path)).save([_dismissed(reason="we already cache at the edge.",
                                                  at="2026-09-20T08:15:00+00:00")])
    tool = _tool(tmp_path, monkeypatch, MeaningEmbedder())
    res = await tool.run(ProposeImprovementsArgs(proposals=[_item()]))
    assert res["written"] == []
    [rej] = res["rejected"]
    assert rej["error"] == (
        'the person rejected a proposal like this on 2026-09-20 ("Cache the pricing lookups"): '
        "we already cache at the edge. Do not propose it again unless you have new evidence that "
        "answers that reason — then say what changed in the rationale.")
    assert rej["matched_by"] == "meaning"
    assert rej["similar_to"] == "agent-old"
    assert [p.id for p in ProposalStore(str(tmp_path)).load()] == ["agent-old"]


async def test_an_unrelated_item_is_written(tmp_path, monkeypatch):
    ProposalStore(str(tmp_path)).save([_dismissed(at="2026-09-20T08:15:00+00:00")])
    tool = _tool(tmp_path, monkeypatch, MeaningEmbedder())
    res = await tool.run(ProposeImprovementsArgs(proposals=[
        _item(title="Validate the signup email", planned_change="Reject malformed addresses."),
    ]))
    assert [w["title"] for w in res["written"]] == ["Validate the signup email"]
    assert res["rejected"] == []


async def test_without_an_embedder_the_word_fallback_refuses_and_says_so(tmp_path, monkeypatch):
    ProposalStore(str(tmp_path)).save([_dismissed(
        title="Cache the pricing service lookups",
        planned_change="Add a cache in front of the pricing service lookups.",
        at="2026-09-20T08:15:00+00:00")])
    tool = _tool(tmp_path, monkeypatch, BrokenEmbedder())
    res = await tool.run(ProposeImprovementsArgs(proposals=[_item(
        title="Cache pricing service lookups",
        planned_change="Put a cache in front of pricing service lookups.")]))
    assert res["written"] == []
    [rej] = res["rejected"]
    assert rej["matched_by"] == "words"
    assert "on 2026-09-20" in rej["error"]


async def test_a_dismissal_from_before_this_change_still_blocks_without_a_date(tmp_path, monkeypatch):
    legacy = {k: v for k, v in _dismissed().to_dict().items()
              if k not in ("dismissed_reason", "dismissed_at")}
    ProposalStore(str(tmp_path)).path.parent.mkdir(parents=True, exist_ok=True)
    import json
    ProposalStore(str(tmp_path)).path.write_text(json.dumps({"proposals": [legacy]}))
    tool = _tool(tmp_path, monkeypatch, MeaningEmbedder())
    res = await tool.run(ProposeImprovementsArgs(proposals=[_item()]))
    [rej] = res["rejected"]
    assert rej["error"].startswith('the person rejected a proposal like this ("Cache the pricing lookups"). ')
    assert not re.search(r"\bon \d{4}-\d{2}-\d{2}\b", rej["error"])


async def test_a_rationale_arguing_with_the_reason_is_still_refused(tmp_path, monkeypatch):
    ProposalStore(str(tmp_path)).save([_dismissed(reason="we already cache at the edge",
                                                  at="2026-09-20T08:15:00+00:00")])
    tool = _tool(tmp_path, monkeypatch, MeaningEmbedder())
    res = await tool.run(ProposeImprovementsArgs(proposals=[_item(
        rationale="The edge cache does not cover logged-in users — new evidence answers the reason.")]))
    assert res["written"] == [] and len(res["rejected"]) == 1


async def test_a_slow_embedder_falls_back_to_words(tmp_path, monkeypatch):
    import time

    class Slow:
        def embed(self, texts):
            time.sleep(0.5)
            return [np.ones(3, dtype=np.float32) for _ in texts]

    monkeypatch.setattr(pit_mod, "EMBED_TIMEOUT_S", 0.05)
    ProposalStore(str(tmp_path)).save([_dismissed(
        title="Cache the pricing service lookups",
        planned_change="Add a cache in front of the pricing service lookups.")])
    tool = _tool(tmp_path, monkeypatch, Slow())
    res = await tool.run(ProposeImprovementsArgs(proposals=[
        _item(title="Cache pricing service lookups",
              planned_change="Put a cache in front of pricing service lookups."),
        _item(title="Validate the signup email", planned_change="Reject malformed addresses."),
    ]))
    assert [r["matched_by"] for r in res["rejected"]] == ["words"]
    assert [w["title"] for w in res["written"]] == ["Validate the signup email"]


def test_the_engine_wires_the_embedder_into_the_tool():
    import inspect
    from glyph.agent import engine
    src = inspect.getsource(engine)
    wire = src[src.index("def _wire_propose_improvements"):]
    wire = wire[:wire.index("_wire_propose_improvements(registry)")]
    assert "pit.embedder = self.embedder" in wire


async def test_the_same_proposal_reworded_under_its_own_id_is_refused(tmp_path, monkeypatch):
    """Same part/category/area/title → the same id. A reworded planned_change can fall below the
    similarity threshold, and it used to come back as "already on the board (dismissed)" — "wrote
    1 of 1", with the date and the reason never said."""
    from glyph.tools.propose_improvements import _pid
    item = _item(title="Cache the pricing lookups", category="performance",
                 planned_change="Swap the storage engine for something entirely different.")
    pid = _pid("", "performance", "", "Cache the pricing lookups")
    ProposalStore(str(tmp_path)).save([_dismissed(pid=pid, reason="we already cache at the edge",
                                                  at="2026-09-20T08:15:00+00:00")])
    res = await _tool(tmp_path, monkeypatch, BrokenEmbedder()).run(
        ProposeImprovementsArgs(proposals=[item]))
    assert res["written"] == [] and res.get("already") == []
    [rej] = res["rejected"]
    assert rej["matched_by"] == "id" and rej["similarity"] == 1.0 and rej["similar_to"] == pid
    assert rej["reason"] == "dismissed"
    assert "on 2026-09-20" in rej["error"] and "we already cache at the edge" in rej["error"]
    assert res["summary"].startswith("wrote 0 of 1")
