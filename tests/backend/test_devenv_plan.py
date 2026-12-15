import json

import pytest

from glyph.devenv.plan import detect_services, load_override, resolve_plan, resolve_project_plan


def _repo(tmp_path, scripts=None, compose=None):
    if scripts is not None:
        (tmp_path / "package.json").write_text(json.dumps({"scripts": scripts}))
    if compose is not None:
        (tmp_path / "docker-compose.yml").write_text(compose)
    return str(tmp_path)


def test_a_compose_file_becomes_a_compose_service(tmp_path):
    root = _repo(tmp_path, compose="services:\n  db:\n    image: postgres\n")
    svc = detect_services(root)
    assert [s.name for s in svc] == ["db"]
    assert svc[0].where == "compose"
    assert svc[0].start == "docker compose up -d db"
    assert svc[0].stop == "docker compose stop db"
    assert svc[0].ready == {"compose_healthy": "db", "timeout": 60}
    assert svc[0].source == "detected"


def test_a_dev_script_becomes_a_host_service(tmp_path):
    root = _repo(tmp_path, scripts={"dev": "next dev", "build": "next build"})
    svc = detect_services(root)
    assert [s.name for s in svc] == ["dev"]
    assert svc[0].where == "host" and svc[0].start == "npm run dev"


def test_only_the_repos_own_commands_are_used(tmp_path):
    # nothing to read → nothing invented
    assert detect_services(str(tmp_path)) == []


def test_the_override_supplies_only_what_detection_cannot_know(tmp_path):
    root = _repo(tmp_path, scripts={"dev": "next dev"},
                 compose="services:\n  web:\n    image: node\n")
    (tmp_path / ".glyph").mkdir()
    (tmp_path / ".glyph" / "dev-env.yaml").write_text(
        "services:\n"
        "  - name: web\n"
        "    where: in-container\n"
        "    container: web\n"
        "    start: pnpm dev\n"
        "    ready: { log: 'ready in' }\n")
    plan = resolve_plan(root)
    web = [s for s in plan if s.name == "web"][0]
    assert web.where == "in-container" and web.container == "web"
    assert web.start == "pnpm dev"
    assert web.ready == {"log": "ready in", "timeout": 60}
    assert web.source == "declared"
    # the detected `dev` script is still there — the override replaced only `web`
    assert "dev" in [s.name for s in plan]


def test_file_order_is_start_order(tmp_path):
    root = _repo(tmp_path, compose="services:\n  db:\n    image: postgres\n  cache:\n    image: redis\n")
    assert [s.name for s in detect_services(root)] == ["db", "cache"]


def test_a_broken_override_is_ignored_rather_than_fatal(tmp_path):
    root = _repo(tmp_path, scripts={"dev": "next dev"})
    (tmp_path / ".glyph").mkdir()
    (tmp_path / ".glyph" / "dev-env.yaml").write_text("services: [oh no\n")
    assert load_override(root) == []
    assert [s.name for s in resolve_plan(root)] == ["dev"]


def test_a_procfile_with_two_entries_produces_two_host_services_in_file_order(tmp_path):
    (tmp_path / "Procfile").write_text("web: node server.js\nworker: node worker.js\n")
    svc = detect_services(str(tmp_path))
    assert [s.name for s in svc] == ["web", "worker"]
    assert svc[0].where == "host" and svc[0].start == "node server.js"
    assert svc[1].where == "host" and svc[1].start == "node worker.js"


def test_a_procfile_comment_and_blank_line_are_ignored(tmp_path):
    (tmp_path / "Procfile").write_text("# this is a comment\n\nweb: node server.js\n")
    svc = detect_services(str(tmp_path))
    assert [s.name for s in svc] == ["web"]


def test_a_makefile_dev_target_produces_make_dev(tmp_path):
    (tmp_path / "Makefile").write_text("dev:\n\tnpm run dev\n")
    svc = detect_services(str(tmp_path))
    assert [s.name for s in svc] == ["dev"]
    assert svc[0].where == "host" and svc[0].start == "make dev"


def test_a_makefile_with_only_unrelated_targets_produces_nothing(tmp_path):
    (tmp_path / "Makefile").write_text("build:\n\tgo build ./...\ndeploy:\n\t./deploy.sh\n")
    assert detect_services(str(tmp_path)) == []


def test_an_unreadable_makefile_yields_nothing_rather_than_raising(tmp_path):
    path = tmp_path / "Makefile"
    path.write_text("dev:\n\tnpm run dev\n")
    path.chmod(0o000)
    try:
        assert detect_services(str(tmp_path)) == []
    finally:
        path.chmod(0o644)


def test_an_unreadable_procfile_yields_nothing_rather_than_raising(tmp_path):
    path = tmp_path / "Procfile"
    path.write_text("web: node server.js\n")
    path.chmod(0o000)
    try:
        assert detect_services(str(tmp_path)) == []
    finally:
        path.chmod(0o644)


def test_an_absent_makefile_and_procfile_yield_nothing(tmp_path):
    assert detect_services(str(tmp_path)) == []


def test_a_makefile_variable_assignment_is_not_mistaken_for_a_target(tmp_path):
    (tmp_path / "Makefile").write_text("dev := docker compose up\nbuild:\n\techo hi\n")
    assert detect_services(str(tmp_path)) == []


def test_makefile_assignment_operators_are_not_targets(tmp_path):
    """The values carry a colon on purpose. Without one there is no colon in the line at all, so the
    `":" not in line` guard rejects it before the assignment check is ever reached — the test would
    pass against code that had no assignment guard whatsoever."""
    for op_line in ["dev ?= a:b\n", "dev += a:b\n", "dev = a:b\n", "dev := a:b\n"]:
        (tmp_path / "Makefile").write_text(op_line)
        assert detect_services(str(tmp_path)) == [], f"failed for: {op_line!r}"


def test_phony_declaration_alone_is_not_a_rule(tmp_path):
    (tmp_path / "Makefile").write_text(".PHONY: dev\n")
    assert detect_services(str(tmp_path)) == []


def test_phony_declaration_plus_a_real_rule_still_yields_one_service(tmp_path):
    (tmp_path / "Makefile").write_text(".PHONY: dev\ndev:\n\tnpm run dev\n")
    svc = detect_services(str(tmp_path))
    assert [s.name for s in svc] == ["dev"]
    assert svc[0].start == "make dev"


def test_a_recipe_line_containing_a_colon_is_not_read_as_a_target(tmp_path):
    (tmp_path / "Makefile").write_text("dev:\n\techo a:b\n")
    svc = detect_services(str(tmp_path))
    assert [s.name for s in svc] == ["dev"]
    assert svc[0].start == "make dev"


@pytest.mark.parametrize("filename", ["compose.yaml", "docker-compose.yaml", "docker-compose.yml"])
def test_every_compose_filename_docker_accepts_is_detected(tmp_path, filename):
    """Detecting only `docker-compose.yml` makes a repo on the modern `compose.yaml` look like it
    has no containers at all — the environment then silently starts without its database."""
    (tmp_path / filename).write_text("services:\n  db:\n    image: postgres\n")
    svc = detect_services(str(tmp_path))
    assert [s.name for s in svc] == ["db"]
    assert svc[0].where == "compose"


def test_a_dev_script_with_a_literal_port_gets_a_real_readiness_check(tmp_path):
    """The live bug spec §3.2 names: a host service carried no `ready` at all, so `ready.py:12-14`
    answered "nothing declared to wait for" on the first poll and the Dev env tab reported
    `npm run dev` ready with zero evidence. Where the repo states a port, it now waits for it."""
    root = _repo(tmp_path, scripts={"dev": "vite --port 3001"})
    svc = detect_services(root)
    assert svc[0].ready == {"port": 3001, "timeout": 60}
    assert svc[0].port == 3001


def test_a_dev_script_that_declares_no_port_is_left_declaring_nothing(tmp_path):
    """No framework→default-port table: `next dev` states nothing, so nothing is invented for it,
    and `ready` stays empty rather than being filled with a guess."""
    root = _repo(tmp_path, scripts={"dev": "next dev"})
    svc = detect_services(root)
    assert svc[0].ready == {}
    assert svc[0].port == 0


def test_the_vite_config_supplies_the_port_the_dev_script_omits(tmp_path):
    root = _repo(tmp_path, scripts={"dev": "vite"})
    (tmp_path / "vite.config.ts").write_text("export default { server: { port: 5273 } }")
    svc = detect_services(root)
    assert svc[0].ready == {"port": 5273, "timeout": 60}


def test_a_procfile_entry_carries_its_own_declared_port(tmp_path):
    (tmp_path / "Procfile").write_text("web: node server.js --port 4000\nworker: node worker.js\n")
    svc = detect_services(str(tmp_path))
    assert svc[0].ready == {"port": 4000, "timeout": 60} and svc[0].port == 4000
    assert svc[1].ready == {} and svc[1].port == 0


def test_a_make_target_declares_nothing_because_its_recipe_is_never_read(tmp_path):
    (tmp_path / "Makefile").write_text("dev:\n\tnpm run dev -- --port 3001\n")
    svc = detect_services(str(tmp_path))
    assert svc[0].ready == {} and svc[0].port == 0


def test_a_compose_services_published_port_is_recorded_without_replacing_its_readiness(tmp_path):
    """`check_ready` resolves exactly ONE kind and tests `port` before `compose_healthy`, so putting
    the published port in `ready` would silently replace the container health check — and a database
    publishing 5432 would never answer an HTTP smoke, timing out where it is ready in a second
    today. The port is recorded; readiness is left alone."""
    root = _repo(tmp_path, compose='services:\n  web:\n    image: nginx\n    ports:\n      - "8080:80"\n')
    svc = detect_services(root)
    assert svc[0].ready == {"compose_healthy": "web", "timeout": 60}
    assert svc[0].port == 8080


def test_nothing_is_written_to_the_repository(tmp_path):
    """Spec §3.2 step 1: readiness is filled in IN MEMORY. `.glyph/dev-env.yaml` lives in the user's
    checkout and §4 forbids writing there — detection must never create it."""
    root = _repo(tmp_path, scripts={"dev": "vite --port 3001"})
    before = sorted(p.name for p in tmp_path.iterdir())
    detect_services(root)
    assert sorted(p.name for p in tmp_path.iterdir()) == before
    assert not (tmp_path / ".glyph").exists()


# ---- Service carries its own root; a project's plan is the union of every part's ----------------

def test_resolve_plan_stamps_every_service_with_the_directory_it_was_resolved_from(tmp_path):
    """`Service.root` stops being implied by a caller-held `working_dir` — it rides on the service
    itself, so a project-level union of several repos' plans can still say where each one runs."""
    root = _repo(tmp_path, scripts={"dev": "next dev"})
    svc = resolve_plan(root)
    assert svc[0].root == root
    assert svc[0].part == ""


def test_a_single_part_project_plan_is_byte_identical_to_resolve_plan(tmp_path):
    """THE SINGLE-PART RULE (mirrors `server._resolve_project_parts`): a project with exactly one
    usable repository must behave EXACTLY as `resolve_plan` alone — same names, no `<part>/` prefix
    — so an environment started before this function existed can still be found and stopped."""
    root = _repo(tmp_path, scripts={"dev": "next dev"})
    plain = resolve_plan(root)
    project = resolve_project_plan([("anything", root)])
    assert [s.name for s in project] == [s.name for s in plain]
    assert [s.root for s in project] == [root]
    assert [s.part for s in project] == [""]


def test_a_two_part_project_plan_unions_both_repositories(tmp_path):
    api = tmp_path / "api"; api.mkdir()
    web = tmp_path / "web"; web.mkdir()
    (api / "package.json").write_text(json.dumps({"scripts": {"dev": "uvicorn app:app"}}))
    (web / "package.json").write_text(json.dumps({"scripts": {"dev": "vite"}}))
    plan = resolve_project_plan([("api", str(api)), ("web", str(web))])
    assert [s.name for s in plan] == ["api/dev", "web/dev"]
    assert [s.root for s in plan] == [str(api), str(web)]
    assert [s.part for s in plan] == ["api", "web"]


def test_service_names_stay_unique_across_parts_that_share_a_script_name(tmp_path):
    """Two repos with an npm `dev` script both detect a service literally named `dev` — the whole
    point of qualifying names is that a tmux window name must be unique within the one session both
    parts share."""
    a = tmp_path / "a"; a.mkdir()
    b = tmp_path / "b"; b.mkdir()
    (a / "package.json").write_text(json.dumps({"scripts": {"dev": "next dev"}}))
    (b / "package.json").write_text(json.dumps({"scripts": {"dev": "next dev"}}))
    plan = resolve_project_plan([("a", str(a)), ("b", str(b))])
    names = [s.name for s in plan]
    assert names == ["a/dev", "b/dev"]
    assert len(set(names)) == len(names)


def test_a_part_with_no_root_dir_contributes_nothing(tmp_path):
    """Filtering the rootless part first leaves exactly one usable part, which is the single-part
    rule's own trigger — so this reduces to `resolve_plan`, unprefixed, same as any other
    one-real-repository project. A third real part is what proves the empty one contributed
    nothing rather than merely being skipped over."""
    root = _repo(tmp_path, scripts={"dev": "next dev"})
    other = tmp_path / "other"; other.mkdir()
    (other / "package.json").write_text(json.dumps({"scripts": {"dev": "vite"}}))
    plan = resolve_project_plan([("real", root), ("ghost", ""), ("second", str(other))])
    assert [s.name for s in plan] == ["real/dev", "second/dev"]


def test_no_parts_at_all_is_an_empty_plan():
    assert resolve_project_plan([]) == []


def test_a_godot_project_declares_its_editor_as_a_service(tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.devenv.plan.default_binary",
                        lambda: "/Applications/Godot.app/Contents/MacOS/Godot")
    (tmp_path / "project.godot").write_text("config_version=5\n")
    services = detect_services(str(tmp_path))
    editor = next(s for s in services if s.name == "godot-editor")
    # "app", not "host": measured on macOS, a Godot started inside a tmux window never binds its
    # Fennara plugin, so this one is launched detached and has no window — see plan.editor_command.
    import sys as _sys
    assert editor.where == ("app" if _sys.platform == "darwin" else "host")
    assert "--editor" in editor.start and "--path" in editor.start
    assert str(tmp_path) in editor.start
    # Readiness is Fennara's report about THIS path, not "the process started".
    assert editor.ready["fennara"] == str(tmp_path)
    assert editor.ready["timeout"] == 180


def test_no_godot_binary_means_no_editor_service(tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.devenv.plan.default_binary", lambda: None)
    (tmp_path / "project.godot").write_text("config_version=5\n")
    assert [s for s in detect_services(str(tmp_path)) if s.name == "godot-editor"] == []


def test_a_project_without_project_godot_declares_no_editor(tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.devenv.plan.default_binary", lambda: "/bin/godot")
    (tmp_path / "package.json").write_text('{"scripts": {"dev": "vite"}}')
    assert [s for s in detect_services(str(tmp_path)) if s.name == "godot-editor"] == []


def test_a_path_with_spaces_is_quoted_in_the_start_command(tmp_path, monkeypatch):
    monkeypatch.setattr("glyph.devenv.plan.default_binary", lambda: "/Apps/My Godot/Godot")
    root = tmp_path / "my game"
    root.mkdir()
    (root / "project.godot").write_text("config_version=5\n")
    editor = next(s for s in detect_services(str(root)) if s.name == "godot-editor")
    # tmux runs this as a shell command line; an unquoted space would split the argv.
    assert "'/Apps/My Godot/Godot'" in editor.start
    assert f"'{root}'" in editor.start
