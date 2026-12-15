from glyph.improve.component_graph import analyse, scan_imports, scan_report
from glyph.knowledge.components import Component


def _write(tmp_path, rel, body):
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")


def _map(api_deps=()):
    return [Component(id="api", name="Api", paths=["src/api"], depends_on=list(api_deps)),
            Component(id="store", name="Store", paths=["src/store"])]


def test_no_components_is_a_no_op(tmp_path):
    _write(tmp_path, "src/api/a.py", "import os\n")
    assert analyse(tmp_path, []) == []


def test_python_undeclared_dependency(tmp_path):
    _write(tmp_path, "src/store/__init__.py", "def save(j): ...\n")
    _write(tmp_path, "src/api/routes.py", "from src.store import save\n")
    found = analyse(tmp_path, _map())
    assert [f.rule_id for f in found] == ["undeclared-dependency"]
    assert found[0].file == "src/api/routes.py" and found[0].line == 1
    assert "not in its declared depends_on" in found[0].message


def test_declared_dependency_on_a_public_symbol_is_clean(tmp_path):
    _write(tmp_path, "src/store/__init__.py", "def save(j): ...\n")
    _write(tmp_path, "src/api/routes.py", "from src.store import save\n")
    assert analyse(tmp_path, _map(api_deps=["store"])) == []


def test_internal_access_through_a_declared_dependency(tmp_path):
    _write(tmp_path, "src/store/__init__.py", "def save(j): ...\n")
    _write(tmp_path, "src/store/guts.py", "def _raw_write(x): ...\ndef raw_write(x): ...\n")
    _write(tmp_path, "src/api/routes.py", "from src.store.guts import raw_write\n")
    found = analyse(tmp_path, _map(api_deps=["store"]))
    assert [f.rule_id for f in found] == ["internal-access"]
    assert "raw_write" in found[0].message and "public contract" in found[0].message


def test_relative_python_import_across_the_boundary(tmp_path):
    _write(tmp_path, "src/store/__init__.py", "def save(j): ...\n")
    _write(tmp_path, "src/api/__init__.py", "")
    _write(tmp_path, "src/api/routes.py", "from ..store import save\n")
    found = analyse(tmp_path, _map())
    assert [f.rule_id for f in found] == ["undeclared-dependency"]


def test_typescript_relative_import(tmp_path):
    _write(tmp_path, "src/store/index.ts", "export function save(j) {}\nexport const X = 1\n")
    _write(tmp_path, "src/api/routes.ts", "import { save } from '../store'\n")
    assert analyse(tmp_path, _map(api_deps=["store"])) == []
    found = analyse(tmp_path, _map())
    assert [f.rule_id for f in found] == ["undeclared-dependency"]


def test_typescript_internal_access(tmp_path):
    _write(tmp_path, "src/store/index.ts", "export function save(j) {}\n")
    _write(tmp_path, "src/store/guts.ts", "export function rawWrite(x) {}\n")
    _write(tmp_path, "src/api/routes.ts", "import { rawWrite } from '../store/guts'\n")
    found = analyse(tmp_path, _map(api_deps=["store"]))
    assert [f.rule_id for f in found] == ["internal-access"]


def test_npm_package_imports_are_ignored(tmp_path):
    _write(tmp_path, "src/api/routes.ts", "import React from 'react'\n")
    assert analyse(tmp_path, _map()) == []


def test_kernel_needs_no_declaration(tmp_path):
    comps = [Component(id="api", name="Api", paths=["src/api"]),
             Component(id="core", name="Core", paths=["src/core"], kind="kernel")]
    _write(tmp_path, "src/core/__init__.py", "def shared(): ...\n")
    _write(tmp_path, "src/api/routes.py", "from src.core import shared\n")
    assert analyse(tmp_path, comps) == []


def test_import_cycle_is_reported(tmp_path):
    _write(tmp_path, "src/store/__init__.py", "from src.api import handle\ndef save(j): ...\n")
    _write(tmp_path, "src/api/__init__.py", "from src.store import save\ndef handle(): ...\n")
    found = analyse(tmp_path, _map(api_deps=["store"]))
    cycles = [f for f in found if f.rule_id == "cycle"]
    assert cycles and "→" in cycles[0].message and cycles[0].severity == "high"


def test_non_derived_contract_suppresses_internal_access(tmp_path):
    # a language we cannot parse must not produce confident "you touched internals" noise
    _write(tmp_path, "src/store/scene.gd", "func _ready():\n\tpass\n")
    _write(tmp_path, "src/api/routes.py", "import os\n")
    assert analyse(tmp_path, _map(api_deps=["store"])) == []


def test_scan_report_names_what_it_could_not_check(tmp_path):
    _write(tmp_path, "src/api/routes.py", "import os\n")
    _write(tmp_path, "src/store/scene.gd", "func _ready():\n\tpass\n")
    rep = scan_report(tmp_path, _map())
    assert rep["checked_files"] == 1
    assert rep["unchecked_files"] == 1 and rep["unchecked_languages"] == [".gd"]


def test_ambiguous_module_name_is_skipped_not_guessed(tmp_path):
    _write(tmp_path, "src/store/util.py", "def a(): ...\n")
    _write(tmp_path, "src/other/util.py", "def a(): ...\n")
    _write(tmp_path, "src/api/routes.py", "import util\n")
    comps = _map() + [Component(id="other", name="Other", paths=["src/other"])]
    assert analyse(tmp_path, comps) == []


def test_scan_imports_records_the_edge(tmp_path):
    _write(tmp_path, "src/store/__init__.py", "def save(j): ...\n")
    _write(tmp_path, "src/api/routes.py", "from src.store import save\n")
    edges = scan_imports(tmp_path, _map())
    assert len(edges) == 1
    e = edges[0]
    assert (e.src, e.dst, e.names) == ("api", "store", ["save"])


def test_typescript_inline_type_import_is_not_a_false_positive(tmp_path):
    # `import { Thing, type Result }` — the modifier must be stripped, or the name reads as
    # "type Result" and never matches the contract (seen on a real repo)
    _write(tmp_path, "src/store/index.ts",
           "export class Saver {}\nexport interface Result { ok: boolean }\n")
    _write(tmp_path, "src/api/routes.ts",
           "import { Saver, type Result } from '../store'\n")
    assert analyse(tmp_path, _map(api_deps=["store"])) == []
