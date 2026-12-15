from glyph.knowledge.components import (RUNAWAY_CAP, Component, ComponentStore, effective_deps,
                                        make_component, norm_path, path_matches, validate)


def _c(cid, paths, deps=(), kind="normal", source="declared"):
    return Component(id=cid, name=cid.title(), purpose="p", paths=list(paths),
                     depends_on=list(deps), kind=kind, source=source)


def test_norm_path_and_matching():
    assert norm_path("./src/api/") == "src/api"
    assert norm_path("src\\api") == "src/api"
    assert path_matches("src/api/auth.py", "src/api")
    assert path_matches("src/api", "src/api")           # the prefix itself
    assert not path_matches("src/apikeys.py", "src/api")  # must not match on a partial segment
    assert not path_matches("src/api/auth.py", "")        # an empty prefix owns nothing


def test_upsert_delete_roundtrip(tmp_path):
    s = ComponentStore(str(tmp_path))
    s.upsert(_c("render", ["src/render"]))
    s.upsert(_c("upload", ["src/upload"]))
    assert {c.id for c in s.load()} == {"render", "upload"}
    assert s.path.is_file() and s.path.parent.name == "components"
    s.upsert(_c("render", ["src/render", "src/render2"]))     # replace by id
    assert len(s.get("render").paths) == 2
    s.delete("upload")
    assert {c.id for c in s.load()} == {"render"}


def test_manifest_lives_in_the_repo_where_git_status_reads_it(tmp_path):
    # A boundary change must be reviewable in a PR, so the manifest is an ordinary tracked file in
    # the user's repository — not under a path any guard treats as machine output.
    s = ComponentStore(str(tmp_path))
    s.save([_c("render", ["src/render"])])
    rel = s.path.relative_to(tmp_path).as_posix()
    assert rel == "docs/components/manifest.json"


def test_owner_of_longest_prefix_wins(tmp_path):
    s = ComponentStore(str(tmp_path))
    s.save([_c("api", ["src/api"]), _c("auth", ["src/api/auth"])])
    assert s.owner_of("src/api/routes.py") == "api"
    assert s.owner_of("src/api/auth/token.py") == "auth"      # nested, longest wins
    assert s.owner_of("README.md") is None                     # unowned paths are free for everyone


def test_foreign_paths_excludes_self(tmp_path):
    s = ComponentStore(str(tmp_path))
    s.save([_c("api", ["src/api"]), _c("ui", ["src/ui"]), _c("core", ["src/core"], kind="kernel")])
    assert set(s.foreign_paths("api")) == {"ui", "core"}       # kernels are foreign for WRITES


def test_effective_deps_adds_kernels_implicitly():
    comps = [_c("api", ["src/api"], deps=["ui"]), _c("ui", ["src/ui"]),
             _c("core", ["src/core"], kind="kernel")]
    assert effective_deps(comps[0], comps) == ["ui", "core"]
    assert "core" not in effective_deps(comps[2], comps)       # a kernel is not its own dependency


def test_validate_accepts_a_clean_map():
    r = validate([_c("api", ["src/api"], deps=["core"]), _c("core", ["src/core"], kind="kernel")])
    assert r["errors"] == []


def test_validate_rejects_ambiguous_ownership():
    r = validate([_c("api", ["src/api"]), _c("other", ["src/api"])])
    assert any("both claim" in e for e in r["errors"])


def test_validate_allows_nesting():
    r = validate([_c("api", ["src/api"]), _c("auth", ["src/api/auth"])])
    assert r["errors"] == []                                   # nesting is resolved by longest-prefix


def test_validate_rejects_unknown_and_self_dependency():
    r = validate([_c("api", ["src/api"], deps=["ghost", "api"])])
    assert any("unknown component 'ghost'" in e for e in r["errors"])
    assert any("depends on itself" in e for e in r["errors"])


def test_validate_rejects_empty_path_that_would_own_everything():
    r = validate([_c("api", [""])])
    assert any("empty path" in e for e in r["errors"]) or any("owns no paths" in w
                                                              for w in r["warnings"])


def test_validate_warns_on_cycle_but_does_not_block():
    r = validate([_c("a", ["src/a"], deps=["b"]), _c("b", ["src/b"], deps=["a"])])
    assert r["errors"] == []                                   # a cycle is the smell, not a refusal
    assert any("dependency cycle" in w for w in r["warnings"])


def test_a_large_project_is_not_an_error():
    # how many components a project has is the analysis's answer, not a configured limit — a SaaS
    # with thirty genuinely distinct functions must not be told to merge them
    many = [_c(f"c{i}", [f"src/c{i}"]) for i in range(30)]
    r = validate(many)
    assert r["errors"] == [] and not any("aim for" in w for w in r["warnings"])


def test_the_runaway_backstop_still_catches_a_looping_model():
    r = validate([_c(f"c{i}", [f"src/c{i}"]) for i in range(RUNAWAY_CAP + 1)])
    assert any("backstop" in e for e in r["errors"])


def test_validate_unassigned_is_always_empty():
    # `unassigned` used to be sourced from the Codebase Atlas's area breakdown (deleted) — nothing
    # populates it now, but the key stays in the shape for API/frontend compatibility.
    r = validate([_c("api", ["src/api"])])
    assert r["unassigned"] == []


def test_load_survives_a_corrupt_or_partial_manifest(tmp_path):
    s = ComponentStore(str(tmp_path))
    s.path.parent.mkdir(parents=True, exist_ok=True)
    s.path.write_text('{"version": 1, "components": [{"name": "no id"}, {"id": "ok"}]}')
    assert [c.id for c in s.load()] == ["ok"]
    s.path.write_text("{ not json")
    assert s.load() == []


def test_make_component_slugs_the_id():
    assert make_component("Video Render").id == "video-render"
