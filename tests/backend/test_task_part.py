"""Repo lanes, Task 1: a plan task's repository, read off its own checks — never asked of anyone."""
from glyph.agent.task_part import backfill_parts, check_paths, derive_part, path_inside
from glyph.knowledge.blueprint import BlueprintStore, TaskNode


def _parts(tmp_path, *names):
    out = {}
    for n in names:
        p = tmp_path / "proj" / n
        p.mkdir(parents=True, exist_ok=True)
        out[n] = str(p)
    return out


def _node(*checks, part=""):
    return TaskNode(id="t", title="T", checks=list(checks), part=part)


def _cmd(c):
    return {"type": "command", "command": c}


def test_a_cd_into_one_part_is_its_address(tmp_path):
    parts = _parts(tmp_path, "web", "api")
    assert derive_part(_node(_cmd(f"cd {parts['api']} && npm test")), parts) == "api"


def test_arguments_redirects_and_option_values_count(tmp_path):
    parts = _parts(tmp_path, "web", "api")
    assert derive_part(_node(_cmd(f"test -f {parts['web']}/src/a.ts")), parts) == "web"
    assert derive_part(_node(_cmd(f"echo x >{parts['web']}/out.txt")), parts) == "web"
    assert derive_part(_node(_cmd(f"npm --prefix={parts['api']} test")), parts) == "api"
    # `cmd` is the auto-detected checks' key; model-written ones use `command`
    assert derive_part(_node({"type": "command", "cmd": f"cd {parts['api']} && make"}), parts) == "api"


def test_file_checks_count(tmp_path):
    parts = _parts(tmp_path, "web", "api")
    assert derive_part(_node({"type": "file_exists", "path": f"{parts['web']}/index.html"}),
                       parts) == "web"
    assert derive_part(_node({"type": "file_contains", "path": f"{parts['api']}/app.py",
                              "text": "x"}), parts) == "api"


def test_every_check_of_the_task_is_read_together(tmp_path):
    parts = _parts(tmp_path, "web", "api")
    node = _node(_cmd(f"cd {parts['web']} && npm test"),
                 {"type": "file_exists", "path": f"{parts['web']}/a"})
    assert derive_part(node, parts) == "web"


def test_a_task_spanning_two_parts_has_no_address(tmp_path):
    parts = _parts(tmp_path, "web", "api")
    assert derive_part(_node(_cmd(f"cd {parts['web']} && npm test"),
                             _cmd(f"cd {parts['api']} && pytest")), parts) == ""
    assert derive_part(_node(_cmd(f"diff {parts['web']}/a {parts['api']}/a")), parts) == ""


def test_relative_paths_are_ignored(tmp_path):
    parts = _parts(tmp_path, "web", "api")
    assert derive_part(_node(_cmd("cd api && npm test"),
                             {"type": "file_exists", "path": "web/x"}), parts) == ""


def test_paths_outside_every_part_say_nothing(tmp_path):
    parts = _parts(tmp_path, "web", "api")
    node = _node(_cmd(f"cd {parts['api']} && /usr/bin/env node x.js > /tmp/out.json"))
    assert derive_part(node, parts) == "api"
    assert derive_part(_node(_cmd("/usr/bin/env true")), parts) == ""


def test_a_sibling_sharing_a_prefix_is_not_a_match(tmp_path):
    parts = _parts(tmp_path, "api", "api-v2")
    assert derive_part(_node(_cmd(f"cd {parts['api-v2']} && npm test")), parts) == "api-v2"
    only_api = {"api": parts["api"]}
    assert derive_part(_node(_cmd(f"cd {parts['api-v2']} && npm test")), only_api) == ""


def test_a_part_reached_through_a_symlink_is_that_part(tmp_path):
    parts = _parts(tmp_path, "web", "api")
    (tmp_path / "link").symlink_to(tmp_path / "proj")
    assert derive_part(_node(_cmd(f"cd {tmp_path / 'link' / 'api'} && npm test")), parts) == "api"


def test_nested_parts_take_the_deepest(tmp_path):
    parts = _parts(tmp_path, "mono")
    (tmp_path / "proj" / "mono" / "pkg").mkdir()
    parts["pkg"] = str(tmp_path / "proj" / "mono" / "pkg")
    assert derive_part(_node(_cmd(f"cd {parts['pkg']} && make")), parts) == "pkg"
    assert derive_part(_node(_cmd(f"cd {parts['mono']} && make")), parts) == "mono"


def test_no_parts_or_no_checks_is_no_address(tmp_path):
    assert derive_part(_node(_cmd("cd /x/api && make")), {}) == ""
    assert derive_part(_node(), _parts(tmp_path, "web")) == ""
    assert derive_part(None, _parts(tmp_path, "api")) == ""        # never raises


def test_path_inside_is_by_boundary():
    assert path_inside("/x/api", "/x/api") and path_inside("/x/api/a", "/x/api")
    assert not path_inside("/x/api-v2", "/x/api") and not path_inside("/x", "/x/api")


def test_check_paths_skips_http_and_survives_an_unparseable_command():
    assert check_paths([{"type": "http_ok", "url": "http://localhost/x"}]) == []
    assert check_paths([{"type": "command", "command": "echo 'unterminated /a/b"}]) == ["/a/b"]


def test_backfill_addresses_only_tasks_without_a_part(tmp_path):
    parts = _parts(tmp_path, "web", "api")
    s = BlueprintStore(str(tmp_path / "bp"))
    s.write_node("s", TaskNode(id="root", title="R", children=["a", "b", "c"]))
    s.write_node("s", TaskNode(id="a", title="A", parent="root",
                               checks=[_cmd(f"cd {parts['web']} && npm test")]))
    s.write_node("s", TaskNode(id="b", title="B", parent="root", part="api",
                               checks=[_cmd(f"cd {parts['web']} && npm test")]))
    s.write_node("s", TaskNode(id="c", title="C", parent="root",
                               checks=[_cmd(f"cd {parts['web']} && x"), _cmd(f"cd {parts['api']} && y")]))
    assert backfill_parts(s, "s", parts) == 1
    assert s.get_node("s", "a").part == "web"
    assert s.get_node("s", "b").part == "api"          # an address is never changed
    assert s.get_node("s", "c").part == ""             # spanning: stays unaddressed
    assert backfill_parts(s, "s", parts) == 0          # idempotent


def test_a_relative_cd_or_file_is_read_from_the_base(tmp_path):
    # Final review #4: explicit checks run from the session's working folder, so that is what a
    # relative path in them means. Without a base they still say nothing (test above).
    parts = _parts(tmp_path, "web", "api")
    base = str(tmp_path / "proj")
    assert derive_part(_node(_cmd("cd api && npm test")), parts, base=base) == "api"
    assert derive_part(_node(_cmd("cd ./api/src && make")), parts, base=base) == "api"
    assert derive_part(_node({"type": "file_exists", "path": "web/index.html"}), parts,
                       base=base) == "web"
    assert derive_part(_node({"type": "file_contains", "path": "api/app.py", "text": "x"}), parts,
                       base=base) == "api"
    # a later relative cd goes on from where the chain stands
    assert derive_part(_node(_cmd(f"cd {parts['api']} && cd src && make")), parts, base=base) == "api"
    assert derive_part(_node(_cmd("cd api && npm test"), _cmd("cd web && npm test")), parts,
                       base=base) == ""                                  # spanning
    # only a cd's target is a place: `test` in `npm test` is not a folder of the base
    assert check_paths([_cmd("npm test")], base=base) == []
    # the base itself is no part: a check run there names none
    assert derive_part(_node(_cmd("cd . && make")), parts, base=base) == ""


def test_backfill_with_a_base_addresses_tasks_whose_checks_are_relative(tmp_path):
    parts = _parts(tmp_path, "web", "api")
    s = BlueprintStore(str(tmp_path / "bp"))
    s.write_node("s", TaskNode(id="root", title="R", children=["a", "b"]))
    s.write_node("s", TaskNode(id="a", title="A", parent="root", checks=[_cmd("cd web && npm test")]))
    s.write_node("s", TaskNode(id="b", title="B", parent="root",
                               checks=[{"type": "file_exists", "path": "api/src/x.ts"}]))
    assert backfill_parts(s, "s", parts) == 0                           # no base: as before
    assert backfill_parts(s, "s", parts, base=str(tmp_path / "proj")) == 2
    assert s.get_node("s", "a").part == "web" and s.get_node("s", "b").part == "api"


def test_a_task_that_names_another_part_has_no_address(tmp_path):
    # Final review #5b: the checks may test one side of a change the task itself says spans two.
    parts = _parts(tmp_path, "render", "api")
    check = _cmd(f"cd {parts['render']} && npm test")
    node = TaskNode(id="t", title="Render-fejl (render + API-side)", checks=[check])
    assert derive_part(node, parts) == ""
    node = TaskNode(id="t", title="Fix the render queue", body="Then update api/routes.ts too.",
                    checks=[check])
    assert derive_part(node, parts) == ""
    node = TaskNode(id="t", title="Fix the queue", acceptance="The API answers 200.", checks=[check])
    assert derive_part(node, parts) == ""
    # naming only its own part, or none, keeps the address
    node = TaskNode(id="t", title="Render-fejl i render", body="See render/src/q.ts.", checks=[check])
    assert derive_part(node, parts) == "render"
    # a word that merely contains a part's name is not that name
    node = TaskNode(id="t", title="Fix rapid rendering", body="apis, capital", checks=[check])
    assert derive_part(node, parts) == "render"


def test_a_named_part_is_matched_whole_and_an_absolute_path_by_where_it_is(tmp_path):
    parts = _parts(tmp_path, "api", "api-v2")
    check = _cmd(f"cd {parts['api-v2']} && npm test")
    assert derive_part(TaskNode(id="t", title="Fix api-v2 paging", checks=[check]), parts) == "api-v2"
    assert derive_part(TaskNode(id="t", title="Port api to api-v2", checks=[check]), parts) == ""
    # an absolute path names the part that holds it, whatever words its folders happen to be
    assert derive_part(TaskNode(id="t", title="T", body=f"Edit {parts['api-v2']}/src/a.ts",
                                checks=[check]), parts) == "api-v2"
    assert derive_part(TaskNode(id="t", title="T", body=f"Compare with {parts['api']}/src/a.ts",
                                checks=[check]), parts) == ""


def test_a_part_that_holds_the_address_is_not_another_part(tmp_path):
    # The project's own folder is a part too; a task naming its project is not spanning parts.
    parts = _parts(tmp_path, "web", "api")
    parts["proj"] = str(tmp_path / "proj")
    check = _cmd(f"cd {parts['web']} && npm test")
    assert derive_part(TaskNode(id="t", title="proj: fix the web header", checks=[check]),
                       parts) == "web"


def test_a_relative_path_in_the_words_names_each_part_it_goes_through(tmp_path):
    parts = _parts(tmp_path, "web", "api")
    check = _cmd(f"cd {parts['web']} && npm test")
    assert derive_part(TaskNode(id="t", title="T", body="Copy web/api/types.ts over", checks=[check]),
                       parts) == ""
