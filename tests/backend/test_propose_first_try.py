"""`propose_improvements` must be hittable in ONE try by a local model.

Seen 2026-10-11 (Glyph session 63c4e2c8): a review filed ~20 findings. The first call (12,983
characters of arguments) came back "planned_change is required", the second (18,148) "part is
required", and only then did the model learn every item also needs `serves`. The third call took
over 90 s to generate and was cut off by the stall limit; the run ended with no report at all.

Three things made that take three tries, each closed here:
- an item's errors were reported one at a time, and `serves` only after everything else passed;
- the schema the model sees said none of planned_change, part or serves was required;
- a refused batch did not say what a valid item looks like, with the real part names and claim ids.
"""
import glyph.tools.propose_improvements as pit_mod
from glyph.knowledge.business_picture import Claim, Leg, Picture, PictureStore, Source
from glyph.knowledge.improve import ProposalStore
from glyph.tools.propose_improvements import ProposeImprovementsArgs, ProposeImprovementsTool
from tests.backend.second_check_fakes import confirm_all

_ALL_CATS = {c: "propose" for c in ("bugfix", "security", "dependencies", "performance", "ui",
                                    "ux", "design", "improvement", "research")}

LANDING = Claim.make("promise", [Source("page", "web/index.html:3", "Book a table in ten seconds",
                                        "2026-09-20")])
FEATURE = Claim.make("capability", [Source("readme", "api/README.md:5", "Exports bookings as CSV",
                                           "2026-09-20")])
SHIPPED = Claim.make("shipped", [Source("pr", "https://example.org/pr/1", "Add booking",
                                        "2026-09-20")])


def _picture():
    return Picture(project_id="p1", legs={"website": Leg("ok", "")},
                   claims=[LANDING, FEATURE, SHIPPED])


class FakeDB:
    def __init__(self, parts, root):
        self._parts = parts
        self._root = root

    async def list_parts(self, project_id):
        return self._parts

    async def get_improve_config(self, project_id):
        return dict(_ALL_CATS)

    async def get_project(self, project_id):
        return {"id": project_id, "root_dir": self._root}

    async def list_sessions(self, project_id):
        return []


def _tool(tmp_path, monkeypatch, *, parts=(), picture=None, kind=""):
    monkeypatch.setattr(pit_mod, "_project_dir", lambda pid: str(tmp_path))
    if picture is not None:
        PictureStore(str(tmp_path)).save(picture)
    rows = []
    for name in parts:
        root = tmp_path / name
        (root / "src").mkdir(parents=True, exist_ok=True)
        (root / "src" / "book.py").write_text("def book():\n    raise NotImplementedError\n")
        rows.append({"name": name, "root_dir": str(root)})
    single = tmp_path / "code"
    (single / "src").mkdir(parents=True, exist_ok=True)
    (single / "src" / "book.py").write_text("def book():\n    raise NotImplementedError\n")
    tool = ProposeImprovementsTool()
    tool.checker = confirm_all
    tool.db = FakeDB(rows, str(single))
    tool.project_id = "p1"
    tool.session_kind = kind
    return tool


def _items_schema(tool) -> dict:
    return tool.json_schema()["function"]["parameters"]["properties"]["proposals"]["items"]


# ---- 1. every error of an item, in one answer ------------------------------------------------------

async def test_every_error_of_an_item_is_reported_in_one_answer(tmp_path, monkeypatch):
    """The three tries of 2026-10-11 in one item: no planned_change, no part, no serves."""
    tool = _tool(tmp_path, monkeypatch, parts=("api", "web"), picture=_picture())
    res = await tool.run(ProposeImprovementsArgs(proposals=[dict(
        category="bugfix", tier="verifiable", title="Booking raises", rationale="r")]))
    assert res["written"] == []
    [rej] = res["rejected"]
    errors = rej["errors"]
    assert any("planned_change" in e for e in errors)
    assert any("part is required" in e for e in errors)
    assert any("serves" in e for e in errors)
    # the joined text still carries all of them, for a reader of `error` alone
    for e in errors:
        assert e in rej["error"]


async def test_a_citation_error_is_reported_with_the_field_errors(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch, parts=("api", "web"))
    res = await tool.run(ProposeImprovementsArgs(proposals=[dict(
        part="api", category="bugfix", tier="verifiable", title="Booking raises", rationale="r",
        file="src/book.py", evidence="this text is not in the file")]))
    [rej] = res["rejected"]
    assert any("planned_change" in e for e in rej["errors"])
    assert any("does not appear" in e for e in rej["errors"])


async def test_a_bad_serves_claim_is_reported_with_the_field_errors(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch, picture=_picture())
    res = await tool.run(ProposeImprovementsArgs(proposals=[dict(
        category="bugfix", tier="verifiable", title="t", rationale="r",
        serves={"kind": "promise", "ref": "c-nope"})]))
    [rej] = res["rejected"]
    assert any("planned_change" in e for e in rej["errors"])
    assert any("c-nope" in e for e in rej["errors"])


async def test_a_valid_item_beside_an_invalid_one_is_still_written(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch, picture=_picture())
    res = await tool.run(ProposeImprovementsArgs(proposals=[
        dict(category="bugfix", tier="verifiable", title="bad", rationale="r"),
        dict(category="bugfix", tier="verifiable", title="good", rationale="r", planned_change="c",
             serves={"kind": "promise", "ref": LANDING.id})]))
    assert [w["title"] for w in res["written"]] == ["good"]
    assert [p.title for p in ProposalStore(str(tmp_path)).load()] == ["good"]


# ---- 2. the schema says what is required, per project ----------------------------------------------

def test_the_prose_fields_are_required_in_the_schema(tmp_path, monkeypatch):
    items = _items_schema(_tool(tmp_path, monkeypatch))
    for name in ("category", "tier", "title", "rationale", "planned_change"):
        assert name in items["required"], name
    assert set(items["properties"]["tier"]["enum"]) == {"verifiable", "subjective", "advisory"}


def test_a_multi_part_project_requires_part_and_names_its_repositories(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch)
    tool.part_names = ["web", "api"]
    items = _items_schema(tool)
    assert "part" in items["required"]
    assert items["properties"]["part"]["enum"] == ["api", "web"]


def test_a_single_repository_project_does_not_require_part(tmp_path, monkeypatch):
    items = _items_schema(_tool(tmp_path, monkeypatch))
    assert "part" not in items["required"]
    assert "enum" not in items["properties"]["part"]


def test_serves_is_required_when_the_business_picture_gate_is_on(tmp_path, monkeypatch):
    items = _items_schema(_tool(tmp_path, monkeypatch, picture=_picture()))
    assert "serves" in items["required"]
    serves = items["properties"]["serves"]
    assert set(serves["properties"]["kind"]["enum"]) == {"promise", "requirement", "defect", "cost"}
    assert "kind" in serves["required"]


def test_serves_is_not_required_without_a_picture_or_in_a_findings_run(tmp_path, monkeypatch):
    assert "serves" not in _items_schema(_tool(tmp_path, monkeypatch))["required"]
    asked = _tool(tmp_path, monkeypatch, picture=_picture(), kind="findings")
    assert "serves" not in _items_schema(asked)["required"]


def test_the_engine_wires_the_part_names_into_the_tool():
    """The schema is built per turn, synchronously; the parts come from the database. The engine
    reads them once per run and hands them to every propose_improvements it wires."""
    import inspect

    from glyph.agent import engine
    src = inspect.getsource(engine.Engine._run)
    wire = src[src.index("def _wire_propose_improvements"):]
    wire = wire[:wire.index("_wire_propose_improvements(registry)")]
    assert "pit.part_names = " in wire


# ---- 3. a refused batch says what a valid item looks like -------------------------------------------

async def test_a_refused_item_comes_back_with_a_template_of_a_valid_one(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch, parts=("api", "web"), picture=_picture())
    res = await tool.run(ProposeImprovementsArgs(proposals=[dict(
        category="bugfix", tier="verifiable", title="t", rationale="r")]))
    template = res["template"]
    for name in ("category", "tier", "title", "rationale", "planned_change", "part", "serves"):
        assert name in template["item"], name
    assert "api" in template["item"]["part"] and "web" in template["item"]["part"]
    ids = {c["id"] for c in template["claims"]}
    assert ids == {LANDING.id, FEATURE.id}         # promises and capabilities, never `shipped`
    assert "template" in res["summary"]


async def test_the_template_leaves_out_what_this_project_does_not_need(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch)              # one repository, no business picture
    res = await tool.run(ProposeImprovementsArgs(proposals=[dict(
        category="bugfix", tier="verifiable", title="t", rationale="r")]))
    template = res["template"]
    assert "part" not in template["item"]
    assert "serves" not in template["item"]
    assert "claims" not in template


async def test_a_clean_batch_carries_no_template(tmp_path, monkeypatch):
    tool = _tool(tmp_path, monkeypatch)
    res = await tool.run(ProposeImprovementsArgs(proposals=[dict(
        category="bugfix", tier="verifiable", title="t", rationale="r", planned_change="c")]))
    assert len(res["written"]) == 1
    assert "template" not in res
