from glyph.builtin.tools import CodeSearchTool, CodeSearchArgs


async def test_requires_working_dir():
    out = await CodeSearchTool().run(CodeSearchArgs(pattern="x"))
    assert out["ok"] is False and "working directory" in out["error"].lower()


async def test_finds_matches_with_file_and_line(tmp_path):
    (tmp_path / "a.py").write_text("def login():\n    return True\n")
    (tmp_path / "b.py").write_text("x = 1\n")
    t = CodeSearchTool()
    t.cwd = str(tmp_path)
    out = await t.run(CodeSearchArgs(pattern="login"))
    assert out["ok"] is True
    assert any("a.py" in m["file"] for m in out["matches"])
    assert all("login" in m["text"] for m in out["matches"])
    assert out["matches"][0]["line"] == 1


async def test_glob_restricts_file_types(tmp_path):
    (tmp_path / "a.py").write_text("TODO fix\n")
    (tmp_path / "a.md").write_text("TODO fix\n")
    t = CodeSearchTool()
    t.cwd = str(tmp_path)
    out = await t.run(CodeSearchArgs(pattern="TODO", glob="*.md"))
    assert out["ok"] is True and out["matches"]
    assert all(m["file"].endswith(".md") for m in out["matches"])


async def test_no_matches_is_ok_empty(tmp_path):
    (tmp_path / "a.py").write_text("hello\n")
    t = CodeSearchTool()
    t.cwd = str(tmp_path)
    out = await t.run(CodeSearchArgs(pattern="zzzznomatch"))
    assert out["ok"] is True and out["matches"] == []


async def test_max_results_caps_and_flags_truncation(tmp_path):
    (tmp_path / "a.py").write_text("\n".join("hit me" for _ in range(50)))
    t = CodeSearchTool()
    t.cwd = str(tmp_path)
    out = await t.run(CodeSearchArgs(pattern="hit", max_results=10))
    assert out["ok"] is True and len(out["matches"]) == 10 and out["truncated"] is True


async def _without_ripgrep(monkeypatch, tmp_path, pattern):
    """The fallback as it runs on a Mac without ripgrep (26/9: the person's)."""
    import shutil
    from glyph.builtin import tools as builtin_tools
    real = shutil.which
    monkeypatch.setattr(builtin_tools.shutil, "which", lambda n: None if n == "rg" else real(n))
    t = CodeSearchTool()
    t.cwd = str(tmp_path)
    return await t.run(CodeSearchArgs(pattern=pattern))


async def test_without_ripgrep_an_alternation_still_finds_each_word(monkeypatch, tmp_path):
    (tmp_path / "ContentView.swift").write_text(
        "static let wineBin = 1\n// Highball's bundled engine\nlet x = 2\n")
    out = await _without_ripgrep(monkeypatch, tmp_path, "wineBin|Highball|sikarugir")
    assert out["ok"] is True
    assert sorted(m["line"] for m in out["matches"]) == [1, 2]


async def test_without_ripgrep_groups_work_and_case_follows_the_pattern(monkeypatch, tmp_path):
    (tmp_path / "a.swift").write_text("func runProcess(x)\nfunc RUNPROCESS()\n")
    out = await _without_ripgrep(monkeypatch, tmp_path, "func (runprocess)")
    assert [m["line"] for m in out["matches"]] == [1, 2]            # lowercase: either case
    out = await _without_ripgrep(monkeypatch, tmp_path, "func runProcess")
    assert [m["line"] for m in out["matches"]] == [1]               # a capital: exact case


async def test_without_ripgrep_build_output_is_not_searched(monkeypatch, tmp_path):
    (tmp_path / "Sources").mkdir()
    (tmp_path / "Sources" / "a.swift").write_text("steamLaunchDiagnostics()\n")
    (tmp_path / ".build").mkdir()
    (tmp_path / ".build" / "Waine.yml").write_text("steamLaunchDiagnostics symbol\n")
    out = await _without_ripgrep(monkeypatch, tmp_path, "steamLaunchDiagnostics")
    assert [m["file"].removeprefix("./") for m in out["matches"]] == ["Sources/a.swift"]


async def test_without_ripgrep_what_git_ignores_is_not_searched(monkeypatch, tmp_path):
    """Session cf3b2853 (2026-11-14): on a Mac without ripgrep the fallback was `grep -r`. It read
    acme-api's gitignored storage/ (1.8 GB, ~20,000 debugbar files) and vendor/, and the search
    timed out after 20 s. ripgrep honours .gitignore, so the fallback has to as well, even when
    the project folder is several repositories and not one."""
    repo = tmp_path / "api"
    (repo / "routes").mkdir(parents=True)
    (repo / "routes" / "api.php").write_text("include 'api_open.php';\n")
    (repo / "storage" / "debugbar").mkdir(parents=True)
    (repo / "storage" / "debugbar" / "01M7.json").write_text('{"route": "api_open.php"}\n')
    (repo / ".gitignore").write_text("/storage/debugbar\n/vendor\n")
    (repo / "vendor").mkdir()
    (repo / "vendor" / "lib.php").write_text("api_open.php\n")
    out = await _without_ripgrep(monkeypatch, tmp_path, "api_open")
    assert out["ok"] is True
    assert [m["file"].removeprefix("./") for m in out["matches"]] == ["api/routes/api.php"]
