from glyph.knowledge.component_block import _SYMBOLS_CAP, component_block, index_lines
from glyph.knowledge.components import Component


def _write(tmp_path, rel, body):
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")


def _map():
    return [Component(id="api", name="Api", purpose="serves http requests", paths=["src/api"],
                      depends_on=["store"]),
            Component(id="store", name="Store", purpose="persists jobs", paths=["src/store"]),
            Component(id="ui", name="Ui", purpose="renders screens", paths=["src/ui"]),
            Component(id="core", name="Core", purpose="shared types", paths=["src/core"],
                      kind="kernel")]


def test_no_components_or_no_assignment_is_a_no_op(tmp_path):
    assert component_block(tmp_path, [], ["api"]) == ""
    assert component_block(tmp_path, _map(), []) == ""
    assert component_block(tmp_path, _map(), ["ghost"]) == ""


def test_block_states_ownership_and_the_flat_index(tmp_path):
    _write(tmp_path, "src/store/__init__.py", "def save(job): ...\n")
    out = component_block(tmp_path, _map(), ["api"])
    assert "one level — there are no sub-components" in out
    assert "- api: serves http requests" in out
    assert "- core (shared): shared types" in out
    assert "You own 'api'" in out
    assert "src/api/" in out
    assert "fails its gate" in out


def test_declared_dependency_contract_is_injected_from_code(tmp_path):
    _write(tmp_path, "src/store/__init__.py", "def save(job, retries: int = 3) -> bool: ...\n")
    out = component_block(tmp_path, _map(), ["api"])
    assert "def save(job, retries: int=3) -> bool" in out
    assert "Do not read into a neighbour's internals" in out


def test_kernel_is_an_implicit_dependency_of_everyone(tmp_path):
    _write(tmp_path, "src/core/__init__.py", "class Job: ...\n")
    out = component_block(tmp_path, _map(), ["ui"])       # ui declares nothing
    assert "class Job" in out


def test_undeclared_neighbour_is_absent(tmp_path):
    _write(tmp_path, "src/ui/__init__.py", "def render(): ...\n")
    out = component_block(tmp_path, _map(), ["api"])       # api does not depend on ui
    assert "def render()" not in out


def test_symbols_are_capped_with_a_pointer_to_read_more(tmp_path):
    body = "\n".join(f"def f{i}(a): ..." for i in range(_SYMBOLS_CAP + 10))
    _write(tmp_path, "src/store/__init__.py", body)
    out = component_block(tmp_path, _map(), ["api"])
    assert "more — read 'store' directly" in out
    assert out.count("def f") == _SYMBOLS_CAP


def test_non_derived_contract_is_labelled_honestly(tmp_path):
    _write(tmp_path, "src/store/scene.gd", "func _ready():\n\tpass\n")
    out = component_block(tmp_path, _map(), ["api"])
    assert "contract not derived from code" in out


def test_cross_cutting_task_may_own_several(tmp_path):
    _write(tmp_path, "src/store/__init__.py", "def save(j): ...\n")
    out = component_block(tmp_path, _map(), ["api", "ui"])
    assert "You own 'api', 'ui'" in out
    assert "src/api/" in out and "src/ui/" in out


def test_index_lines_without_a_focus_lists_everything_capped():
    many = [Component(id=f"c{i}", name=f"C{i}", purpose="p", paths=[f"src/c{i}"])
            for i in range(20)]
    lines = index_lines(many)
    assert lines[-1].strip().startswith("… and 8 other component(s)")


def test_the_index_shows_the_neighbourhood_not_an_alphabetical_slice():
    # the thing that makes this work on a big project: at thirty components, "the first twelve"
    # showed a task an arbitrary slice of the map
    comps = [Component(id="api", name="Api", purpose="serves http", paths=["src/api"],
                       depends_on=["store"]),
             Component(id="store", name="Store", purpose="persists", paths=["src/store"]),
             Component(id="reports", name="Reports", purpose="reads the api", paths=["src/reports"],
                       depends_on=["api"]),
             Component(id="core", name="Core", purpose="shared", paths=["src/core"], kind="kernel")]
    comps += [Component(id=f"far{i}", name=f"Far{i}", purpose="unrelated", paths=[f"src/far{i}"])
              for i in range(25)]
    lines = "\n".join(index_lines(comps, ["api"]))
    assert "- api:" in lines                      # me
    assert "- store:" in lines                    # what I use
    assert "- reports:" in lines                  # who my changes reach
    assert "- core (shared):" in lines            # shared code is everyone's
    assert "far0" not in lines and "far9" not in lines
    assert "25 other component(s) this task does not touch" in lines


def test_the_block_stays_the_same_size_as_the_project_grows():
    def block_for(n):
        comps = [Component(id="api", name="Api", purpose="serves http", paths=["src/api"])]
        comps += [Component(id=f"x{i}", name=f"X{i}", purpose="unrelated", paths=[f"src/x{i}"])
                  for i in range(n)]
        return component_block("/nowhere", comps, ["api"])
    small, huge = block_for(4), block_for(60)
    assert abs(len(huge) - len(small)) < 60       # only the "… and N others" tail differs
