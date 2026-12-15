from glyph.builtin.tools import FilesTool, FilesArgs


async def test_write_then_read(tmp_path):
    t = FilesTool()
    p = str(tmp_path / "note.txt")
    w = await t.run(FilesArgs(action="write", path=p, content="hello"))
    assert w["ok"] is True
    r = await t.run(FilesArgs(action="read", path=p))
    assert r["ok"] is True and r["content"] == "hello"


async def test_list_directory(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    out = await FilesTool().run(FilesArgs(action="list", path=str(tmp_path)))
    assert "a.txt" in out["entries"]


async def test_read_missing_file_is_error(tmp_path):
    out = await FilesTool().run(FilesArgs(action="read", path=str(tmp_path / "nope")))
    assert out["ok"] is False and "error" in out


async def test_edit_replaces_text(tmp_path):
    p = tmp_path / "f.txt"
    p.write_text("alpha beta")
    out = await FilesTool().run(FilesArgs(action="edit", path=str(p), find="beta", replace="gamma"))
    assert out["ok"] is True
    assert p.read_text() == "alpha gamma"


async def test_base_dir_resolves_relative_paths(tmp_path):
    t = FilesTool()
    t.base_dir = str(tmp_path)
    w = await t.run(FilesArgs(action="write", path="sub/note.txt", content="hi"))
    assert w["ok"] is True
    # written under base_dir, not the process cwd
    assert (tmp_path / "sub" / "note.txt").read_text() == "hi"
    r = await t.run(FilesArgs(action="read", path="sub/note.txt"))
    assert r["ok"] is True and r["content"] == "hi"


async def test_base_dir_does_not_touch_absolute_paths(tmp_path):
    t = FilesTool()
    t.base_dir = str(tmp_path / "ignored")
    p = tmp_path / "abs.txt"
    out = await t.run(FilesArgs(action="write", path=str(p), content="x"))
    assert out["ok"] is True and p.read_text() == "x"


async def test_files_tool_blocks_glyphs_own_source(tmp_path):
    # Working on a USER project — reading Glyph's own code is refused (the agent kept wandering
    # into the tool's repo and mistaking it for the project).
    import os
    from glyph.config import GLYPH_ROOT
    tool = FilesTool()
    tool.base_dir = str(tmp_path)
    res = await tool.run(FilesArgs(action="read", path=os.path.join(GLYPH_ROOT, "backend", "pyproject.toml")))
    assert res["ok"] is False and "Glyph" in res["error"]


async def test_files_tool_allows_glyph_when_explicitly_chosen():
    # If the user deliberately set the working dir inside Glyph, it's allowed (developing Glyph).
    import os
    from glyph.config import GLYPH_ROOT
    tool = FilesTool()
    tool.base_dir = os.path.join(GLYPH_ROOT, "backend")
    res = await tool.run(FilesArgs(action="read", path="pyproject.toml"))
    assert res["ok"] is True and "glyph" in res["content"].lower()


async def test_files_outside_project_asks_and_is_denied(tmp_path):
    # A path outside the working dir must ask the user; denial refuses the operation.
    proj = tmp_path / "proj"; proj.mkdir()
    outside = tmp_path / "other.txt"; outside.write_text("secret")
    asked = []
    tool = FilesTool()
    tool.base_dir = str(proj)
    async def approver(path, action):
        asked.append((path, action)); return False
    tool.approver = approver
    res = await tool.run(FilesArgs(action="read", path=str(outside)))
    assert res["ok"] is False
    # Honest, unambiguous rejection: says OUTSIDE (not "does not exist"), and names the actual
    # absolute project directory so the model can't paraphrase this as a missing file.
    assert "outside" in res["error"]
    assert "does not exist" not in res["error"]
    assert str(proj) in res["error"]
    assert asked and asked[0][1] == "read"


async def test_files_outside_project_message_uses_absolute_base_even_if_relative(tmp_path, monkeypatch):
    # Defensive belt-and-suspenders: even if a relative working_dir somehow reaches the files
    # tool, confinement resolves it absolute and the rejection message shows the absolute path,
    # never the raw relative string (which would be meaningless/misleading to read).
    monkeypatch.chdir(tmp_path)
    (tmp_path / "proj").mkdir()
    outside = tmp_path / "other.txt"; outside.write_text("secret")
    tool = FilesTool()
    tool.base_dir = "proj"   # relative, resolves under tmp_path since we chdir'd there
    async def approver(path, action):
        return False
    tool.approver = approver
    res = await tool.run(FilesArgs(action="read", path=str(outside)))
    assert res["ok"] is False
    assert "outside" in res["error"]
    abs_proj = str(tmp_path / "proj")
    assert abs_proj in res["error"]                 # absolute path shown
    assert "directory proj " not in res["error"]    # never the bare relative literal


async def test_files_outside_project_proceeds_when_approved(tmp_path):
    proj = tmp_path / "proj"; proj.mkdir()
    outside = tmp_path / "other.txt"; outside.write_text("hello")
    tool = FilesTool()
    tool.base_dir = str(proj)
    async def approver(path, action):
        return True
    tool.approver = approver
    res = await tool.run(FilesArgs(action="read", path=str(outside)))
    assert res["ok"] is True and res["content"] == "hello"


async def test_files_inside_project_never_asks(tmp_path):
    proj = tmp_path / "proj"; proj.mkdir()
    (proj / "a.txt").write_text("x")
    asked = []
    tool = FilesTool()
    tool.base_dir = str(proj)
    async def approver(path, action):
        asked.append(path); return False
    tool.approver = approver
    res = await tool.run(FilesArgs(action="read", path="a.txt"))   # relative → inside project
    assert res["ok"] is True and asked == []


async def test_vision_blocks_glyph_own_code():
    import os
    from glyph.builtin.tools import VisionTool, VisionArgs
    from glyph.config import GLYPH_ROOT
    tool = VisionTool()
    res = await tool.run(VisionArgs(path=os.path.join(GLYPH_ROOT, "backend", "glyph", "server.py"),
                                    question="hvad ser du?"))
    assert res["ok"] is False
    assert "screenshot_b64" not in res


async def test_vision_reads_a_normal_path(tmp_path):
    from glyph.builtin.tools import VisionTool, VisionArgs
    img = tmp_path / "pic.png"
    img.write_bytes(b"\x89PNG not-a-real-image")
    tool = VisionTool()
    res = await tool.run(VisionArgs(path=str(img), question="hvad?"))
    assert res["ok"] is True
    assert "screenshot_b64" in res


def test_a_sibling_part_is_inside_the_project(tmp_path):
    """The files tool asks before touching anything outside its base directory. On a multi-repo
    project the base is the ONE part the session starts in, so reading a sibling part raised
    "files read outside the project directory: .../acme-socket-redis/package.json" — about a
    directory that is squarely inside the project.

    The shell approver already draws this line correctly (`auto_approved_dir`); this is the same
    correction for files. `base_dir` still resolves relative paths — only the containment question
    widens to the project's own repositories."""
    from glyph.builtin.tools import FilesTool

    api = tmp_path / "api"; api.mkdir()
    sock = tmp_path / "socket"; sock.mkdir()
    outside = tmp_path / "elsewhere"; outside.mkdir()

    t = FilesTool()
    t.base_dir = str(api)
    t.part_roots = [str(api), str(sock)]

    assert t._within_base(api / "routes.php") is True
    assert t._within_base(sock / "package.json") is True, "a sibling part is inside the project"
    assert t._within_base(outside / "secrets.txt") is False
    # A path that merely starts with a part's characters is not inside it.
    assert t._within_base(tmp_path / "socket-old" / "x") is False

    # With no parts recorded, behaviour is exactly what it was: the base alone.
    t2 = FilesTool()
    t2.base_dir = str(api)
    assert t2._within_base(api / "a.php") is True
    assert t2._within_base(sock / "package.json") is False
