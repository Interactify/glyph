# tests/backend/test_propose_improvements_tool.py
"""The `propose_improvements` tool: the agent's only way to put findings on the Improve board.
One item, one Fix, one PR — taken one at a time so each can be tested separately. This is the
write path a chat-driven review currently has no access to."""
import glyph.tools.propose_improvements as pit_mod
from tests.backend.second_check_fakes import confirm_all
from glyph.improve.attention import AWAITING_CAP
from glyph.knowledge.improve import ProposalStore
from glyph.tools.propose_improvements import MAX_BATCH, ProposeImprovementsArgs, ProposeImprovementsTool

_ALL_CATS = {"bugfix": "propose", "security": "propose", "dependencies": "propose",
             "performance": "propose", "ui": "propose", "ux": "propose", "design": "propose",
             "improvement": "propose", "research": "propose"}


class FakeDB:
    """Only what the tool actually calls — extended here, not made optional in production code."""

    def __init__(self, parts=None, categories=None, root_dir=""):
        self._parts = parts if parts is not None else []
        self._categories = dict(categories) if categories is not None else dict(_ALL_CATS)
        self._root_dir = root_dir

    async def list_parts(self, project_id):
        return self._parts

    async def get_improve_config(self, project_id):
        return dict(self._categories)

    async def get_project(self, project_id):
        return {"id": project_id, "root_dir": self._root_dir}

    async def list_sessions(self, project_id):
        return []


def _tool(tmp_path, monkeypatch, *, parts=None, categories=None, project_id="proj1", root_dir=""):
    monkeypatch.setattr(pit_mod, "_project_dir", lambda pid: str(tmp_path))
    tool = ProposeImprovementsTool()
    tool.checker = confirm_all        # the second check, confirming everything (explicit)
    tool.db = FakeDB(parts=parts, categories=categories, root_dir=root_dir)
    tool.project_id = project_id
    return tool


def _item(**overrides):
    base = dict(part="backend", area="glyph/foo.py", category="bugfix", tier="verifiable",
                title="Fix the thing", rationale="It's broken; verified by the new test passing.",
                planned_change="Change X to Y in foo.py.")
    base.update(overrides)
    return base


async def test_writes_valid_proposals_of_every_tier(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch)
    args = ProposeImprovementsArgs(proposals=[
        _item(tier="verifiable", title="A mechanical fix"),
        _item(tier="subjective", area="glyph/admin", title="Refactor admin auth", category="design"),
        _item(tier="advisory", title="Consider a bigger rewrite", category="improvement"),
    ])
    result = await tool.run(args)
    assert result["ok"] is True
    assert len(result["written"]) == 3
    assert result["rejected"] == []

    saved = ProposalStore(str(tmp_path)).load()
    assert len(saved) == 3
    assert {p.status for p in saved} == {"proposed"}
    titles = {p.title for p in saved}
    assert titles == {"A mechanical fix", "Refactor admin auth", "Consider a bigger rewrite"}


async def test_rejects_subjective_without_area_but_keeps_others(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch)
    args = ProposeImprovementsArgs(proposals=[
        _item(tier="subjective", area="", title="No area given"),
        _item(tier="verifiable", title="Fine on its own"),
    ])
    result = await tool.run(args)
    assert result["ok"] is True
    assert len(result["written"]) == 1
    assert result["written"][0]["title"] == "Fine on its own"
    assert len(result["rejected"]) == 1
    assert result["rejected"][0]["title"] == "No area given"
    assert "area" in result["rejected"][0]["error"].lower()

    saved = ProposalStore(str(tmp_path)).load()
    assert len(saved) == 1
    assert saved[0].title == "Fine on its own"


async def test_rejects_unknown_category_rather_than_inventing_one(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch)
    args = ProposeImprovementsArgs(proposals=[_item(category="architecture")])
    result = await tool.run(args)
    assert result["ok"] is True
    assert result["written"] == []
    assert len(result["rejected"]) == 1
    assert "category" in result["rejected"][0]["error"].lower()
    assert ProposalStore(str(tmp_path)).load() == []


async def test_rejects_missing_part_on_multi_repo_project(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch, parts=[{"name": "backend"}, {"name": "frontend"}])
    args = ProposeImprovementsArgs(proposals=[_item(part="")])
    result = await tool.run(args)
    assert result["ok"] is True
    assert result["written"] == []
    assert len(result["rejected"]) == 1
    assert "part" in result["rejected"][0]["error"].lower()
    assert ProposalStore(str(tmp_path)).load() == []


async def test_rejects_unknown_part_on_multi_repo_project(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch, parts=[{"name": "backend"}, {"name": "frontend"}])
    args = ProposeImprovementsArgs(proposals=[_item(part="mobile-app")])
    result = await tool.run(args)
    assert result["written"] == []
    assert len(result["rejected"]) == 1
    assert "part" in result["rejected"][0]["error"].lower()


async def test_empty_part_ok_on_single_repo_project(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch, parts=[])  # no parts recorded at all
    args = ProposeImprovementsArgs(proposals=[_item(part="")])
    result = await tool.run(args)
    assert len(result["written"]) == 1
    assert ProposalStore(str(tmp_path)).load()[0].part == ""


async def test_missing_required_prose_fields_rejected(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch)
    args = ProposeImprovementsArgs(proposals=[
        _item(title=""), _item(rationale=""), _item(planned_change=""),
    ])
    result = await tool.run(args)
    assert result["written"] == []
    assert len(result["rejected"]) == 3


async def test_invalid_tier_rejected(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch)
    args = ProposeImprovementsArgs(proposals=[_item(tier="maybe")])
    result = await tool.run(args)
    assert result["written"] == []
    assert "tier" in result["rejected"][0]["error"].lower()


async def test_invalid_est_risk_rejected_valid_defaults_to_med(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch)
    args = ProposeImprovementsArgs(proposals=[
        _item(title="bad risk", est_risk="catastrophic"),
        _item(title="default risk", est_risk=""),
    ])
    result = await tool.run(args)
    assert len(result["written"]) == 1
    assert len(result["rejected"]) == 1
    saved = {p.title: p for p in ProposalStore(str(tmp_path)).load()}
    assert saved["default risk"].est_risk == "med"


async def test_id_stable_across_reproposals_keeps_dismissed_dismissed(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch)
    item = _item(title="Same recommendation twice")
    result1 = await tool.run(ProposeImprovementsArgs(proposals=[item]))
    pid = result1["written"][0]["id"]

    store = ProposalStore(str(tmp_path))
    store.set_status(pid, "dismissed")

    result2 = await tool.run(ProposeImprovementsArgs(proposals=[item]))
    # It used to be reported as written while add_new silently skipped it; now it is refused and
    # the model is told the person rejected it (test_rejections.py covers the rewording case).
    assert result2["written"] == []
    assert result2["rejected"][0]["similar_to"] == pid

    saved = ProposalStore(str(tmp_path)).load()
    assert len(saved) == 1                       # not duplicated
    assert saved[0].status == "dismissed"         # re-proposing never revives it


async def test_id_carried_into_source_rule_id(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch)
    result = await tool.run(ProposeImprovementsArgs(proposals=[_item(title="carries rule_id")]))
    pid = result["written"][0]["id"]
    saved = ProposalStore(str(tmp_path)).load()[0]
    assert saved.id == pid
    assert saved.source.get("rule_id") == pid


async def test_batch_capped_and_result_says_when_fewer_written(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch)
    items = [_item(title=f"item {i}") for i in range(MAX_BATCH + 5)]
    result = await tool.run(ProposeImprovementsArgs(proposals=items))
    assert result["given"] == MAX_BATCH + 5
    # Every item of the batch was considered: the first AWAITING_CAP were written, and the rest —
    # all of equal rank — were refused for a full list (test_attention_budget.py), not dropped.
    assert len(result["written"]) == AWAITING_CAP
    assert len(result["written"]) + len(result["rejected"]) == MAX_BATCH
    assert result["truncated"] is True
    # silent truncation is exactly the bug this must not repeat: the summary must SAY it wrote fewer.
    assert str(MAX_BATCH) in result["summary"]
    assert str(MAX_BATCH + 5) in result["summary"]

    saved = ProposalStore(str(tmp_path)).load()
    assert len(saved) == AWAITING_CAP


async def test_does_not_disturb_existing_proposals_in_other_categories(tmp_path, monkeypatch):
    from glyph.knowledge.improve import Proposal
    tool = _tool(tmp_path, monkeypatch)
    store = ProposalStore(str(tmp_path))
    existing = Proposal(id="scanner-1", category="dependencies", area="package.json",
                        title="Bump left-pad", rationale="CVE", planned_change="bump it",
                        tier="verifiable", source={"tool": "npm-audit", "rule_id": "CVE-1",
                                                    "file": "package.json", "line": None},
                        est_risk="high", status="proposed", part="backend")
    store.save([existing])

    result = await tool.run(ProposeImprovementsArgs(proposals=[_item(category="bugfix")]))
    assert len(result["written"]) == 1

    saved = {p.id: p for p in ProposalStore(str(tmp_path)).load()}
    assert len(saved) == 2
    assert saved["scanner-1"].to_dict() == existing.to_dict()   # completely untouched


async def test_no_project_id_is_graceful():
    tool = ProposeImprovementsTool()
    result = await tool.run(ProposeImprovementsArgs(proposals=[_item()]))
    assert result["ok"] is False
    assert "project" in result["error"].lower()


async def test_no_proposals_given_is_graceful(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch)
    result = await tool.run(ProposeImprovementsArgs(proposals=[]))
    assert result["ok"] is False
    assert "error" in result


# ---------------------------------------------------------------------------
# Evidence, checked by code.
#
# A four-repo review filed three findings against `acme-render-v2` — `potrace`,
# `@nivo/annotations`, `next-mdx-remote`, all with a file and a line number. None of the three is
# in that repository; all three belong to a different part, and the cited line was past the end of
# a 38-line file. Nothing checked, so all three landed on the board looking like the rest.
#
# Every one of those claims is a `grep` away from being disproved. So grep.
# ---------------------------------------------------------------------------

def _repo(tmp_path, name, files):
    root = tmp_path / name
    for rel, body in files.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body)
    root.mkdir(parents=True, exist_ok=True)
    return str(root)


async def test_a_finding_filed_against_the_wrong_repository_is_rejected(tmp_path, monkeypatch):
    """Both repos have a package.json, so the path alone proves nothing. The quote settles it."""
    api = _repo(tmp_path, "api", {"package.json": '{"dependencies": {"potrace": "^2.1.8"}}\n'})
    renderer = _repo(tmp_path, "renderer", {"package.json": '{"dependencies": {"axios": "^1.6.7"}}\n'})
    tool = _tool(tmp_path / "store", monkeypatch, parts=[
        {"name": "api", "root_dir": api}, {"name": "renderer", "root_dir": renderer}])

    args = ProposeImprovementsArgs(proposals=[
        _item(part="renderer", area="package.json", title="Drop potrace",
              file="package.json", evidence='"potrace"'),
    ])
    result = await tool.run(args)
    assert result["written"] == []
    assert "package.json" in result["rejected"][0]["error"]
    assert ProposalStore(str(tmp_path / "store")).load() == []


async def test_a_path_that_is_not_in_that_part_at_all_is_rejected(tmp_path, monkeypatch):
    api = _repo(tmp_path, "api", {"composer.json": "{}\n"})
    renderer = _repo(tmp_path, "renderer", {"package.json": "{}\n"})
    tool = _tool(tmp_path / "store", monkeypatch, parts=[
        {"name": "api", "root_dir": api}, {"name": "renderer", "root_dir": renderer}])

    result = await tool.run(ProposeImprovementsArgs(proposals=[
        _item(part="renderer", title="Laravel is EOL", file="composer.json")]))
    assert result["written"] == []
    assert "renderer" in result["rejected"][0]["error"]


async def test_the_same_finding_is_written_against_the_part_that_has_it(tmp_path, monkeypatch):
    api = _repo(tmp_path, "api", {"package.json": '{"dependencies": {"potrace": "^2.1.8"}}\n'})
    renderer = _repo(tmp_path, "renderer", {"package.json": '{"dependencies": {"axios": "^1.6.7"}}\n'})
    tool = _tool(tmp_path / "store", monkeypatch, parts=[
        {"name": "api", "root_dir": api}, {"name": "renderer", "root_dir": renderer}])

    args = ProposeImprovementsArgs(proposals=[
        _item(part="api", area="package.json", title="Drop potrace",
              file="package.json", evidence='"potrace"'),
    ])
    result = await tool.run(args)
    assert result["rejected"] == []
    assert len(result["written"]) == 1


async def test_evidence_that_is_not_in_the_file_is_rejected(tmp_path, monkeypatch):
    api = _repo(tmp_path, "api", {"composer.json": '{"require": {"laravel/framework": "^8.0"}}\n'})
    tool = _tool(tmp_path / "store", monkeypatch, parts=[{"name": "api", "root_dir": api}])

    args = ProposeImprovementsArgs(proposals=[
        _item(part="api", area="composer.json", title="Laravel 10 is EOL",
              file="composer.json", evidence='"laravel/framework": "^10.0"'),
    ])
    result = await tool.run(args)
    assert result["written"] == []
    assert "evidence" in result["rejected"][0]["error"].lower()


async def test_evidence_matches_across_indentation(tmp_path, monkeypatch):
    """A model quoting a line rarely reproduces its leading whitespace or internal runs exactly.
    Rejecting on that would teach it to stop citing evidence, which is the opposite of the point."""
    api = _repo(tmp_path, "api", {"composer.json": '{\n    "require": {\n        "laravel/framework":  "^8.0"\n    }\n}\n'})
    tool = _tool(tmp_path / "store", monkeypatch, parts=[{"name": "api", "root_dir": api}])

    args = ProposeImprovementsArgs(proposals=[
        _item(part="api", area="composer.json", title="Laravel 8 is EOL",
              file="composer.json", evidence='"laravel/framework": "^8.0"'),
    ])
    result = await tool.run(args)
    assert result["rejected"] == [] and len(result["written"]) == 1


async def test_a_part_prefixed_path_still_resolves(tmp_path, monkeypatch):
    """`<part>/<path>` is the addressing convention everywhere else in the project layer, so a
    model that writes it is following the house style, not making a mistake."""
    api = _repo(tmp_path, "api", {"composer.json": '{"require": {"laravel/framework": "^8.0"}}\n'})
    tool = _tool(tmp_path / "store", monkeypatch, parts=[
        {"name": "api", "root_dir": api}, {"name": "web", "root_dir": _repo(tmp_path, "web", {})}])

    args = ProposeImprovementsArgs(proposals=[
        _item(part="api", area="composer.json", title="Laravel 8 is EOL",
              file="api/composer.json", evidence='"laravel/framework"'),
    ])
    result = await tool.run(args)
    assert result["rejected"] == [] and len(result["written"]) == 1


async def test_a_line_past_the_end_of_the_file_is_rejected(tmp_path, monkeypatch):
    """"package.json linje 43" in a 38-line file. The number is the whole citation."""
    api = _repo(tmp_path, "api", {"package.json": "\n".join(f"line {i}" for i in range(1, 39)) + "\n"})
    tool = _tool(tmp_path / "store", monkeypatch, parts=[{"name": "api", "root_dir": api}])

    args = ProposeImprovementsArgs(proposals=[
        _item(part="api", area="package.json", title="Heavy native binding",
              file="package.json", line=43),
    ])
    result = await tool.run(args)
    assert result["written"] == []
    assert "38" in result["rejected"][0]["error"]


async def test_evidence_without_a_file_is_rejected(tmp_path, monkeypatch):
    api = _repo(tmp_path, "api", {"composer.json": "{}\n"})
    tool = _tool(tmp_path / "store", monkeypatch, parts=[{"name": "api", "root_dir": api}])
    args = ProposeImprovementsArgs(proposals=[
        _item(part="api", title="Something", evidence="some text", file=""),
    ])
    result = await tool.run(args)
    assert result["written"] == []
    assert "file" in result["rejected"][0]["error"].lower()


async def test_a_finding_about_no_file_in_particular_still_goes_through(tmp_path, monkeypatch):
    """"No tests anywhere in this repository" cites nothing and is not thereby untrustworthy."""
    api = _repo(tmp_path, "api", {"composer.json": "{}\n"})
    tool = _tool(tmp_path / "store", monkeypatch, parts=[{"name": "api", "root_dir": api}])
    args = ProposeImprovementsArgs(proposals=[
        _item(part="api", tier="advisory", category="improvement", title="No tests at all",
              file="", line=None),
    ])
    result = await tool.run(args)
    assert result["rejected"] == [] and len(result["written"]) == 1


async def test_a_path_cannot_climb_out_of_its_part(tmp_path, monkeypatch):
    api = _repo(tmp_path, "api", {"composer.json": "{}\n"})
    _repo(tmp_path, "web", {"secret.json": "{}\n"})
    tool = _tool(tmp_path / "store", monkeypatch, parts=[
        {"name": "api", "root_dir": api}, {"name": "web", "root_dir": str(tmp_path / "web")}])
    args = ProposeImprovementsArgs(proposals=[
        _item(part="api", title="Reaching sideways", file="../web/secret.json"),
    ])
    result = await tool.run(args)
    assert result["written"] == []


async def test_a_single_repository_project_checks_against_its_own_root(tmp_path, monkeypatch):
    """No parts at all — the common case — must gain the same check, not skip it."""
    root = _repo(tmp_path, "solo", {"app.py": "import os\n"})
    tool = _tool(tmp_path / "store", monkeypatch, parts=[], root_dir=root)
    ok = await tool.run(ProposalArgs := ProposeImprovementsArgs(proposals=[
        _item(part="", area="app.py", title="Fine", file="app.py", evidence="import os")]))
    assert ok["rejected"] == [] and len(ok["written"]) == 1

    bad = await tool.run(ProposeImprovementsArgs(proposals=[
        _item(part="", area="app.py", title="Nope", file="nowhere.py")]))
    assert bad["written"] == []


async def test_an_absolute_path_in_the_named_part_is_accepted(tmp_path, monkeypatch):
    """On a multi-repo project a session is rooted in ONE part, and an absolute path is the only
    way the agent can read a sibling's file — it is also the exact string the read echoes back.
    Rejecting it says something false, and the correction it invites is to drop the evidence."""
    api = _repo(tmp_path, "api", {"composer.json": '{"require": {"laravel/framework": "^8.0"}}\n'})
    tool = _tool(tmp_path / "store", monkeypatch, parts=[
        {"name": "api", "root_dir": api}, {"name": "web", "root_dir": _repo(tmp_path, "web", {})}])

    result = await tool.run(ProposeImprovementsArgs(proposals=[
        _item(part="api", area="composer.json", title="Laravel 8 is EOL",
              file=f"{api}/composer.json", evidence='"laravel/framework": "^8.0"')]))
    assert result["rejected"] == [] and len(result["written"]) == 1


async def test_an_absolute_path_outside_the_named_part_is_still_refused(tmp_path, monkeypatch):
    api = _repo(tmp_path, "api", {"composer.json": "{}\n"})
    web = _repo(tmp_path, "web", {"secret.json": "{}\n"})
    tool = _tool(tmp_path / "store", monkeypatch, parts=[
        {"name": "api", "root_dir": api}, {"name": "web", "root_dir": web}])

    result = await tool.run(ProposeImprovementsArgs(proposals=[
        _item(part="api", title="Reaching sideways", file=f"{web}/secret.json")]))
    assert result["written"] == []


async def test_the_stored_path_is_the_one_that_exists_in_the_repository(tmp_path, monkeypatch):
    """What is typed is not what is stored. A `<part>/`-prefixed or absolute path persisted raw
    gives every downstream consumer a path the checkout does not have: the issue permalink 404s,
    the Fix directive sends the run hunting for `api/composer.json` inside api, and the gate's
    regression oracle compares it against repo-relative scanner findings and can never match."""
    api = _repo(tmp_path, "api", {"composer.json": '{"require": {"laravel/framework": "^8.0"}}\n'})
    tool = _tool(tmp_path / "store", monkeypatch, parts=[
        {"name": "api", "root_dir": api}, {"name": "web", "root_dir": _repo(tmp_path, "web", {})}])

    await tool.run(ProposeImprovementsArgs(proposals=[
        _item(part="api", area="composer.json", title="Prefixed", file="api/composer.json"),
        _item(part="api", area="composer.json", title="Absolute", file=f"{api}/composer.json"),
    ]))
    stored = {p.title: p.source.get("file") for p in ProposalStore(str(tmp_path / "store")).load()}
    assert stored == {"Prefixed": "composer.json", "Absolute": "composer.json"}
