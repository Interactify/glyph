"""The enforcement layer: the pure classifier, the FilesTool gate, and dev_env.changed_paths —
the three pieces the post-leaf boundary verdict is built from."""
import pytest

from glyph.builtin.tools import FilesArgs, FilesTool
from glyph.knowledge.components import Component, is_generated, scope_violations


def _map():
    return [Component(id="api", name="Api", paths=["src/api"]),
            Component(id="store", name="Store", paths=["src/store"], generated=["src/store/pb/*"]),
            Component(id="core", name="Core", paths=["src/core"], kind="kernel")]


# ---- the pure classifier -------------------------------------------------
def test_no_map_or_no_assignment_is_a_no_op():
    assert scope_violations(["src/store/x.py"], [], ["api"]) == []
    assert scope_violations(["src/store/x.py"], _map(), []) == []


def test_own_paths_and_unowned_paths_are_allowed():
    assert scope_violations(["src/api/a.py", "README.md", "tests/test_api.py"], _map(), ["api"]) == []


def test_a_neighbours_path_is_a_violation():
    assert scope_violations(["src/store/db.py"], _map(), ["api"]) == [("src/store/db.py", "store")]


def test_a_kernel_is_still_write_protected():
    # everyone may READ shared code; only its own tasks may write it
    assert scope_violations(["src/core/types.py"], _map(), ["api"]) == [("src/core/types.py", "core")]


def test_generated_output_is_exempt():
    assert is_generated("src/store/pb/gen.py", _map())
    assert scope_violations(["src/store/pb/gen.py"], _map(), ["api"]) == []


def test_a_cross_cutting_task_may_own_several():
    assert scope_violations(["src/api/a.py", "src/store/b.py"], _map(), ["api", "store"]) == []


# ---- the FilesTool gate --------------------------------------------------
def _tool(tmp_path, ids):
    t = FilesTool()
    t.base_dir = str(tmp_path)
    t.component_scope = {"ids": ids, "components": _map()}
    return t


def _seed(tmp_path):
    for rel in ("src/api/a.py", "src/store/db.py", "src/store/pb/gen.py", "README.md"):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x = 1\n")


@pytest.mark.asyncio
async def test_write_into_a_neighbour_is_refused_with_no_approval_path(tmp_path):
    _seed(tmp_path)
    t = _tool(tmp_path, ["api"])
    asked = []
    t.approver = lambda p, a: asked.append(p) or True     # would approve — must never be consulted
    res = await t.run(FilesArgs(action="write", path="src/store/db.py", content="hacked"))
    assert res["ok"] is False and "belongs to component 'store'" in res["error"]
    assert asked == []
    assert (tmp_path / "src/store/db.py").read_text() == "x = 1\n"


@pytest.mark.asyncio
async def test_reading_a_neighbours_internals_goes_through_the_approver(tmp_path):
    _seed(tmp_path)
    t = _tool(tmp_path, ["api"])

    async def deny(_p, _a):
        return False
    t.approver = deny
    res = await t.run(FilesArgs(action="read", path="src/store/db.py"))
    assert res["ok"] is False and "public interface" in res["error"]

    async def allow(_p, _a):
        return True
    t.approver = allow
    ok = await t.run(FilesArgs(action="read", path="src/store/db.py"))
    assert ok["ok"] is True


@pytest.mark.asyncio
async def test_own_unowned_and_generated_paths_are_untouched(tmp_path):
    _seed(tmp_path)
    t = _tool(tmp_path, ["api"])
    t.approver = None
    assert (await t.run(FilesArgs(action="write", path="src/api/a.py", content="y = 2")))["ok"]
    assert (await t.run(FilesArgs(action="write", path="README.md", content="hi")))["ok"]
    assert (await t.run(FilesArgs(action="write", path="src/store/pb/gen.py", content="g")))["ok"]


@pytest.mark.asyncio
async def test_the_agent_can_always_reach_its_own_tree(tmp_path):
    """Only `.glyph/` is Glyph's own — `docs/atlas/` used to get the same exemption while Glyph wrote
    it, but the atlas is deleted and nothing writes there any more, so it is scored like any other
    path now (test_a_component_owning_docs_atlas_is_a_boundary_like_any_other, below)."""
    _seed(tmp_path)
    t = _tool(tmp_path, ["api"])
    # The task tree is READ past the boundary — with an approver that says no to everything, so the
    # exemption is what lets it through. It is not WRITTEN through `files` by anyone: the task tools
    # own it (test_the_task_tree_is_not_the_sub_agents_to_edit), and that refusal is not a boundary.
    tree = tmp_path / ".glyph" / "blueprints" / "s1"
    tree.mkdir(parents=True)
    (tree / "root.md").write_text("---\nid: root\n---\n")

    async def _no(*a):
        return False
    t.approver = _no
    res = await t.run(FilesArgs(action="read", path=".glyph/blueprints/s1/root.md"))
    assert res["ok"], res.get("error")


@pytest.mark.asyncio
async def test_a_component_owning_docs_atlas_is_a_boundary_like_any_other(tmp_path):
    """The atlas that used to write `docs/atlas/` is deleted; a file sitting there now is the
    person's own, like any other, and a write into it from a task that doesn't own it is refused —
    no special case."""
    comps = [Component(id="api", name="Api", paths=["src/api"]),
             Component(id="docs", name="Docs", paths=["docs/atlas"])]
    t = FilesTool()
    t.base_dir = str(tmp_path)
    t.component_scope = {"ids": ["api"], "components": comps}
    (tmp_path / "docs" / "atlas").mkdir(parents=True)
    (tmp_path / "docs" / "atlas" / "_project.md").write_text("mine")
    asked = []
    t.approver = lambda p, a: asked.append(p) or True     # would approve — must never be consulted
    res = await t.run(FilesArgs(action="write", path="docs/atlas/_project.md", content="hacked"))
    assert res["ok"] is False and "belongs to component 'docs'" in res["error"]
    assert asked == []
    assert (tmp_path / "docs" / "atlas" / "_project.md").read_text() == "mine"


@pytest.mark.asyncio
async def test_no_component_scope_behaves_exactly_as_before(tmp_path):
    _seed(tmp_path)
    t = FilesTool()
    t.base_dir = str(tmp_path)
    t.approver = None
    assert t.component_scope is None
    assert (await t.run(FilesArgs(action="write", path="src/store/db.py", content="fine")))["ok"]


# ---- dev_env.changed_paths ----------------------------------------------
@pytest.mark.asyncio
async def test_changed_paths_parses_porcelain_and_hides_nothing():
    """The atlas is deleted, so `docs/atlas/` is the person's ordinary docs directory. Hiding it
    from the component gate means a task whose only change landed there is judged as having
    touched no component at all — and, via `_is_work`, as having done no work."""
    from glyph.agent.dev_env import changed_paths
    porcelain = ("?? src/api/new.py\n"
                 " M src/store/db.py\n"
                 'R  old.py -> "src/api/renamed.py"\n'
                 "?? docs/atlas/_project.md\n")

    async def fake(cmd):
        if "is-inside-work-tree" in cmd:
            return 0, "true\n"
        return 0, porcelain

    got = await changed_paths("/repo", run_command=fake)
    assert got == ["src/api/new.py", "src/store/db.py", "src/api/renamed.py",
                   "docs/atlas/_project.md"]


@pytest.mark.asyncio
async def test_changed_paths_is_graceful_outside_git():
    from glyph.agent.dev_env import changed_paths

    async def fake(_cmd):
        return 128, "not a git repository"

    assert await changed_paths("/repo", run_command=fake) == []
    assert await changed_paths("", run_command=fake) == []


# ---- code_search --------------------------------------------------------
@pytest.mark.asyncio
async def test_code_search_rejects_a_path_outside_the_working_dir(tmp_path):
    from glyph.builtin.tools import CodeSearchArgs, CodeSearchTool
    (tmp_path / "proj").mkdir()
    t = CodeSearchTool()
    t.cwd = str(tmp_path / "proj")
    for bad in ("../", "/etc", "../other-project"):
        res = await t.run(CodeSearchArgs(pattern="x", path=bad))
        assert res["ok"] is False and "outside the working directory" in res["error"]


def test_code_search_roots_follow_the_component_scope():
    from glyph.builtin.tools import CodeSearchTool
    t = CodeSearchTool()
    t.cwd = "/repo"
    assert t._roots(None) == ["."]                       # unscoped: search everything, as before
    t.component_scope = {"ids": ["api"], "components": _map()}
    assert t._roots(None) == ["src/api"]                 # scoped: only my own paths
    assert t._roots("src/api/routes") == ["src/api/routes"]   # a request inside the scope is honoured
    assert t._roots("src/store") == ["src/api"]          # a request outside it does not widen the scope


# ---- shell: best-effort detection, never a claim of confinement ----------
def test_shell_detects_an_obvious_cross_boundary_path():
    from glyph.tools.shell import crosses_component
    scope = {"ids": ["api"], "components": _map()}
    assert crosses_component("cat src/store/db.py", "/repo", scope) == "store"
    assert crosses_component("sed -n '1,80p' src/store/db.py", "/repo", scope) == "store"
    assert crosses_component("cat src/api/a.py", "/repo", scope) is None
    assert crosses_component("cat README.md", "/repo", scope) is None
    assert crosses_component("cat src/store/pb/gen.py", "/repo", scope) is None   # generated
    assert crosses_component("cat src/store/db.py", "/repo", None) is None        # unscoped no-op


def test_shell_detector_is_honest_about_what_it_misses():
    # documented blind spots — asserted so nobody later mistakes this for real confinement
    from glyph.tools.shell import crosses_component
    scope = {"ids": ["api"], "components": _map()}
    assert crosses_component("grep -r secret .", "/repo", scope) is None
    assert crosses_component("python -c \"print(open('src/store/db.py').read())\"", "/repo", scope) is None


def test_shell_flags_docs_atlas_like_any_other_owned_path():
    """No special case for `docs/atlas/` any more — a shell command touching it crosses a boundary
    exactly like any other path a component declares as its own."""
    from glyph.tools.shell import crosses_component
    scope = {"ids": ["api"], "components": [Component(id="api", name="Api", paths=["src/api"]),
                                            Component(id="docs", name="Docs", paths=["docs/atlas"])]}
    assert crosses_component("cat docs/atlas/_project.md", "/repo", scope) == "docs"


@pytest.mark.asyncio
async def test_shell_asks_rather_than_refuses(tmp_path):
    from glyph.tools.shell import ShellArgs, ShellTool
    t = ShellTool()
    t.cwd = str(tmp_path)
    t.component_scope = {"ids": ["api"], "components": _map()}

    async def deny(_cmd, _action):
        return False
    t.component_approver = deny
    res = await t.run(ShellArgs(command="cat src/store/db.py"))
    assert res["denied"] is True and "reaches into component 'store'" in res["stderr"]

    async def allow(_cmd, _action):
        return True
    t.component_approver = allow
    ok = await t.run(ShellArgs(command="echo hi src/store/db.py"))
    assert ok.get("denied") is not True
