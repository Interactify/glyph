import pytest

from glyph.improve.component_audit import FAN_IN_CAP, SURFACE_CAP, audit
from glyph.knowledge.component_metrics import MetricsStore
from glyph.knowledge.components import Component


def _write(tmp_path, rel, body):
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")


def _map():
    return [Component(id="api", name="Api", paths=["src/api"]),
            Component(id="store", name="Store", paths=["src/store"])]


def test_no_component_map_is_a_no_op(tmp_path):
    assert audit(str(tmp_path), []) == []


def test_boundary_violations_become_advisory_proposals(tmp_path):
    _write(tmp_path, "src/store/__init__.py", "def save(j): ...\n")
    _write(tmp_path, "src/api/routes.py", "from src.store import save\n")
    props = audit(str(tmp_path), _map())
    undeclared = [p for p in props if p.source.get("rule_id") == "undeclared-dependency"]
    assert undeclared
    p = undeclared[0]
    assert p.category == "boundary" and p.tier == "advisory"
    assert "src/api/routes.py" in p.rationale


async def test_advisory_tier_can_never_be_auto_dispatched(tmp_path, monkeypatch):
    # the whole "Glyph proposes, you approve" guarantee. This used to grep the word "advisory" out of
    # dispatch_fix_run's SOURCE, which broke the moment a comment mentioned "dependency advisory" —
    # so it asks the function instead, which is the guarantee itself and can't be tripped by prose.
    from glyph.knowledge.improve import ProposalStore
    import glyph.improve.dispatch as d
    _write(tmp_path, "src/store/__init__.py", "def save(j): ...\n")
    _write(tmp_path, "src/api/routes.py", "from src.store import save\n")
    props = audit(str(tmp_path), _map())
    assert props and all(p.tier == "advisory" for p in props)

    pdir = tmp_path / "app"; pdir.mkdir()
    ProposalStore(str(pdir)).save(props)
    monkeypatch.setattr(d, "project_dir", lambda pid: str(pdir))
    # db/engine/run_command are never reached: the tier is refused before anything else happens.
    res = await d.dispatch_fix_run(None, None, "p1", props[0].id, run_command=None)
    assert res["ok"] is False and res["session_id"] is None


def test_split_proposal_from_measured_context_failures(tmp_path):
    _write(tmp_path, "src/api/a.py", "def a(): ...\n")
    proj = tmp_path / "app"
    m = MetricsStore(str(proj))
    for i, sess in enumerate(["s1", "s1", "s2"]):
        m.record_split(["api"], sess, f"n{i}")
    props = audit(str(tmp_path), _map(), project_dir=str(proj))
    split = [p for p in props if p.id.startswith("split-context")]
    assert split and "3 task(s) inside 'api'" in split[0].rationale
    assert "2 separate sessions" in split[0].rationale


def test_split_proposal_when_a_component_outgrows_the_window(tmp_path):
    _write(tmp_path, "src/api/big.py", "# pad\n" * 20000)
    props = audit(str(tmp_path), _map(), context_limit=4096)
    assert any(p.id.startswith("split-size") for p in props)
    # a bigger window means the same component is fine — the threshold follows the model
    assert not any(p.id.startswith("split-size")
                   for p in audit(str(tmp_path), _map(), context_limit=200000))


def test_wide_public_surface_is_flagged(tmp_path):
    _write(tmp_path, "src/api/__init__.py",
           "\n".join(f"def f{i}(a): ..." for i in range(SURFACE_CAP + 5)))
    props = audit(str(tmp_path), _map())
    assert any(p.id.startswith("split-surface") for p in props)


def test_a_widely_shared_component_is_proposed_as_the_kernel(tmp_path):
    comps = [Component(id="core", name="Core", paths=["src/core"])]
    _write(tmp_path, "src/core/__init__.py", "def shared(): ...\n")
    for i in range(FAN_IN_CAP):
        cid = f"c{i}"
        comps.append(Component(id=cid, name=cid, paths=[f"src/{cid}"], depends_on=["core"]))
        _write(tmp_path, f"src/{cid}/__init__.py", "from src.core import shared\n")
    props = audit(str(tmp_path), comps)
    kernel = [p for p in props if p.id.startswith("kernel")]
    assert kernel and "shared foundation" in kernel[0].rationale


def test_mutual_dependence_proposes_a_merge(tmp_path):
    # the counter-force that keeps the list from only ever growing
    _write(tmp_path, "src/api/__init__.py", "from src.store import save\ndef handle(): ...\n")
    _write(tmp_path, "src/store/__init__.py", "from src.api import handle\ndef save(j): ...\n")
    props = audit(str(tmp_path), _map())
    merge = [p for p in props if p.id.startswith("merge")]
    assert merge and merge[0].source["components"] == ["api", "store"]


def test_proposal_ids_are_stable_across_runs(tmp_path):
    _write(tmp_path, "src/store/__init__.py", "def save(j): ...\n")
    _write(tmp_path, "src/api/routes.py", "from src.store import save\n")
    a = {p.id for p in audit(str(tmp_path), _map())}
    b = {p.id for p in audit(str(tmp_path), _map())}
    assert a == b and a           # re-running must not duplicate the board


# ---- metrics store -------------------------------------------------------
def test_metrics_are_idempotent_per_session_and_node(tmp_path):
    m = MetricsStore(str(tmp_path))
    assert m.record_split(["api"], "s1", "n1") is True
    assert m.record_split(["api"], "s1", "n1") is False      # a retry cannot inflate the evidence
    assert m.load().splits == {"api": 1}


def test_metrics_threshold_needs_more_than_one_session(tmp_path):
    m = MetricsStore(str(tmp_path))
    for i in range(5):
        m.record_split(["api"], "s1", f"n{i}")
    assert m.over_threshold() == []                          # one bad task is not a bad component
    m.record_split(["api"], "s2", "n9")
    assert m.over_threshold() == [("api", 6, 2)]


def test_metrics_survive_a_corrupt_file(tmp_path):
    m = MetricsStore(str(tmp_path))
    m.path.parent.mkdir(parents=True, exist_ok=True)
    m.path.write_text("{ not json")
    assert m.load().splits == {}
