import json

from glyph.agent.repo_digest import build_digest, project_headline


def test_digest_lists_structure_stack_and_scripts(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "node_modules").mkdir()  # must be skipped
    (tmp_path / "README.md").write_text("# x")
    (tmp_path / "package.json").write_text(json.dumps({
        "name": "app",
        "dependencies": {"next": "14", "react": "18"},
        "scripts": {"build": "next build", "test": "vitest", "dev": "next dev"},
    }))
    d = build_digest(str(tmp_path))
    assert "src/" in d and "README.md" in d
    assert "node_modules" not in d           # skipped
    assert "Node/JS" in d and "next" in d     # stack + framework
    assert "build" in d and "test" in d       # scripts


def test_digest_detects_python_and_make(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'")
    (tmp_path / "Makefile").write_text("build:\n\techo hi\ntest:\n\tpytest\n")
    d = build_digest(str(tmp_path))
    assert "Python" in d
    assert "Make-targets" in d and "build" in d and "test" in d


def test_digest_empty_for_missing_dir(tmp_path):
    assert build_digest(str(tmp_path / "nope")) == ""


def test_digest_is_capped_for_huge_repo(tmp_path):
    """build_digest must cap its output to ~3000 chars and include a '… (truncated)'
    marker so the model knows it's a partial view. This prevents the digest from
    dominating the context window on an 8k-window model."""
    # Create 40 top-level entries with very long names (80 chars each) so that
    # the structure line alone blows past the 3000-char cap.
    long_name = "a" * 78  # 78-char dir name → "a"*78 + "/" = 79 chars per entry
    for i in range(40):
        (tmp_path / f"{long_name}_{i:02d}").mkdir()
    # Add a Makefile with many long target names to also pad the output.
    targets = "\n".join(f"{'target_' + 'x' * 50}_{i}:\n\techo {i}" for i in range(20))
    (tmp_path / "Makefile").write_text(targets + "\n")
    d = build_digest(str(tmp_path))
    assert len(d) <= 3200, f"Digest too long: {len(d)} chars (should be capped at ~3000)"
    assert "truncated" in d.lower(), (
        f"Expected a '… (truncated)' marker in the capped digest. "
        f"Got {len(d)} chars: {d[:200]!r}…"
    )


# ---- project_headline: the multi-repository project map -----------------------
# `composed_headline` was deleted with the atlas and nothing replaced it, so on a multi-repo
# solution the system prompt's project map described only the repository the session sat in — one
# quarter of the solution, presented as the whole. Rebuilt WITHOUT any atlas input: the parts and
# their roots are enough.

def _part(tmp_path, name: str, **files) -> tuple[str, str]:
    d = tmp_path / name
    d.mkdir()
    for fname, content in files.items():
        (d / fname.replace("__", ".")).write_text(content)
    return name, str(d)


def test_a_single_part_project_map_is_unchanged(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'")
    only = ("api", str(tmp_path))
    assert project_headline(str(tmp_path), parts=[only]) == build_digest(str(tmp_path))
    assert project_headline(str(tmp_path), parts=[]) == build_digest(str(tmp_path))
    assert project_headline(str(tmp_path)) == build_digest(str(tmp_path))


def test_a_multi_repo_project_map_describes_every_part(tmp_path):
    api = _part(tmp_path, "api", pyproject__toml="[project]\nname='api'")
    web = _part(tmp_path, "web", package__json=json.dumps(
        {"name": "web", "dependencies": {"next": "14"}, "scripts": {"build": "next build"}}))

    # The session is standing in `api`; the map must still describe `web`.
    headline = project_headline(api[1], parts=[api, web])

    assert "## api" in headline and "## web" in headline
    assert api[1] in headline and web[1] in headline
    assert "Python" in headline                      # api's own stack
    assert "Node/JS" in headline and "next" in headline   # web's, which work_dir alone cannot see


def test_a_part_whose_directory_cannot_be_read_is_still_named(tmp_path):
    api = _part(tmp_path, "api", pyproject__toml="[project]\nname='api'")
    ghost = ("render", str(tmp_path / "gone"))

    headline = project_headline(api[1], parts=[api, ghost])

    assert "## render" in headline
    assert "could not be read" in headline


def test_the_multi_repo_map_is_capped_as_a_whole(tmp_path):
    """N repositories must not multiply the cap by N — the whole point of `_DIGEST_CAP` is that the
    map cannot dominate a small model's window."""
    parts = []
    for i in range(6):
        d = tmp_path / f"part{i}"
        d.mkdir()
        for j in range(40):
            (d / ("z" * 78 + f"_{j:02d}")).mkdir()
        parts.append((f"part{i}", str(d)))

    headline = project_headline(parts[0][1], parts=parts)

    assert len(headline) <= 3200, len(headline)
    assert "truncated" in headline.lower()
