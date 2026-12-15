from glyph.knowledge.components import Component
from glyph.knowledge.contract_extract import (Contract, contract_hash, extract, owned_files,
                                              symbols_for_file)


def _comp(paths=("src/api",), **kw):
    return Component(id="api", name="Api", purpose="serves requests", paths=list(paths), **kw)


def _write(tmp_path, rel, body):
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")
    return p


def test_python_top_level_publics_with_signatures(tmp_path):
    _write(tmp_path, "src/api/routes.py", """
def handle(req, timeout: int = 30) -> dict:
    return {}

async def stream(req):
    ...

def _private(x):
    ...

class Router:
    def __init__(self, base: str):
        ...
    def add(self, path, fn):
        ...
    def _internal(self):
        ...
""")
    c = extract(tmp_path, _comp())
    assert c.derived is True
    assert "def handle(req, timeout: int=30) -> dict" in c.symbols
    assert "async def stream(req)" in c.symbols
    assert "class Router" in c.symbols
    assert "def Router.add(self, path, fn)" in c.symbols
    assert not any("_private" in s for s in c.symbols)
    assert not any("_internal" in s for s in c.symbols)


def test_python_dunder_all_wins_over_the_underscore_rule(tmp_path):
    _write(tmp_path, "src/api/mod.py", """
__all__ = ["kept", "_deliberately_exported"]

def kept(a): ...
def dropped(a): ...
def _deliberately_exported(a): ...
""")
    c = extract(tmp_path, _comp())
    names = " ".join(c.symbols)
    assert "kept" in names and "_deliberately_exported" in names
    assert "def dropped" not in names


def test_entry_file_is_the_surface_when_it_carries_symbols(tmp_path):
    _write(tmp_path, "src/api/__init__.py", "def public_api(x): ...\n")
    _write(tmp_path, "src/api/internals.py", "def helper(y): ...\n")
    c = extract(tmp_path, _comp())
    assert any("public_api" in s for s in c.symbols)
    assert not any("helper" in s for s in c.symbols)


def test_empty_entry_file_falls_through_to_every_file(tmp_path):
    _write(tmp_path, "src/api/__init__.py", "\n")
    _write(tmp_path, "src/api/core.py", "def real(x): ...\n")
    c = extract(tmp_path, _comp())
    assert any("real" in s for s in c.symbols)


def test_typescript_exports(tmp_path):
    _write(tmp_path, "src/api/index.ts", """
export function render(a: string): void {}
export const LIMIT = 5
export class Job {}
export interface Options {}
export type Id = string
function hidden() {}
export { hidden as visible, other }
""")
    c = extract(tmp_path, _comp())
    joined = " | ".join(c.symbols)
    assert "export function render" in joined
    assert "export const LIMIT" in joined
    assert "export class Job" in joined
    assert "export interface Options" in joined
    assert "export type Id" in joined
    assert "export visible" in joined and "export other" in joined
    assert "hidden()" not in joined


def test_go_and_rust_exported_identifiers(tmp_path):
    _write(tmp_path, "src/api/main.go", """
package api
func Serve(addr string) error { return nil }
func internal() {}
type Config struct{}
""")
    c = extract(tmp_path, _comp())
    assert "Serve" in c.symbols and "Config" in c.symbols and "internal" not in c.symbols

    _write(tmp_path, "src/rs/lib.rs", """
pub fn start(port: u16) {}
fn hidden() {}
pub struct Engine;
""")
    c2 = extract(tmp_path, Component(id="rs", name="Rs", paths=["src/rs"]))
    assert "pub start" in c2.symbols and "pub Engine" in c2.symbols
    assert not any("hidden" in s for s in c2.symbols)


def test_unparsable_language_is_marked_not_derived(tmp_path):
    _write(tmp_path, "src/api/scene.gd", "func _ready():\n\tpass\n")
    c = extract(tmp_path, _comp())
    assert c.derived is False and c.symbols == []
    assert c.notes == "serves requests"            # prose fallback, honestly labelled


def test_tests_and_generated_files_are_excluded(tmp_path):
    _write(tmp_path, "src/api/core.py", "def real(x): ...\n")
    _write(tmp_path, "src/api/test_core.py", "def test_thing(): ...\n")
    _write(tmp_path, "src/api/pb/gen.py", "def generated_symbol(): ...\n")
    c = extract(tmp_path, _comp(generated=["src/api/pb"]))
    joined = " ".join(c.symbols)
    assert "real" in joined
    assert "test_thing" not in joined and "generated_symbol" not in joined


def test_symbols_for_file_returns_none_for_unsupported(tmp_path):
    p = _write(tmp_path, "a.md", "# hi")
    assert symbols_for_file(p) is None


def test_syntax_error_does_not_raise(tmp_path):
    _write(tmp_path, "src/api/broken.py", "def (:::\n")
    c = extract(tmp_path, _comp())
    assert isinstance(c, Contract) and c.symbols == []


def test_hash_is_stable_over_order_and_reflow(tmp_path):
    a = contract_hash(["def b()", "def a()"])
    b = contract_hash(["def a()", "def b()", "def a()"])
    assert a == b
    assert contract_hash(["def a()"]) != a


def test_owned_files_handles_a_single_file_path(tmp_path):
    _write(tmp_path, "src/one.py", "def x(): ...\n")
    files = owned_files(tmp_path, Component(id="one", name="One", paths=["src/one.py"]))
    assert [p.name for p in files] == ["one.py"]


def test_missing_path_is_not_an_error(tmp_path):
    c = extract(tmp_path, _comp(paths=["src/does-not-exist"]))
    assert c.symbols == [] and c.derived is False


def test_module_level_constants_are_part_of_the_surface(tmp_path):
    # `from x import MAX_THING` is an ordinary use; omitting constants made the boundary graph
    # report false "reaching into internals"
    _write(tmp_path, "src/api/config.py", """
MAX_THING = 12
TARGET_MIN, TARGET_MAX = 5, 9
DEFAULT_NAME: str = "x"
_PRIVATE = 1
mutable_state = []
""")
    c = extract(tmp_path, _comp())
    assert "MAX_THING" in c.symbols and "DEFAULT_NAME" in c.symbols
    assert "TARGET_MIN" in c.symbols and "TARGET_MAX" in c.symbols
    assert "_PRIVATE" not in c.symbols
    assert "mutable_state" not in c.symbols     # module state is not an interface
