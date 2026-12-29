"""Wave-1 built-in tools."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Literal, Optional

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator

from glyph.tools.base import MALFORMED_TOOL_CALL, Tool
from glyph.agent.engine_detect import is_cpp_conversion_path, is_godot_editor_path
from glyph.config import resolve_working_dir

MAX_FILE = 200_000  # chars returned to the model
BIG_READ = 4_000    # a whole-file read past this is told it could have asked for a range
EDIT_CONTEXT = 2    # lines shown either side of an edit, so the model need not re-read


def _path_is_glyph_own_code(p, base_dir) -> bool:
    """True if `p` is inside Glyph's own repo — UNLESS base_dir is under the repo (the user is
    deliberately working ON Glyph). Shared by FilesTool and VisionTool."""
    from glyph.config import GLYPH_ROOT
    try:
        root = os.path.realpath(GLYPH_ROOT)
        rp = os.path.realpath(str(p))
        if not (rp == root or rp.startswith(root + os.sep)):
            return False
        if base_dir and os.path.realpath(str(base_dir)).startswith(root):
            return False  # user is deliberately working on Glyph itself
        return True
    except Exception:
        return False


def _is_task_tree_path(p: Path) -> bool:
    """Inside a `.glyph/blueprints/` directory — the task tree the plan executor owns.

    A sub-agent on a real run rewrote its own node's status to `done` in the manifest before its
    checks had run. The executor overwrote it minutes later, so nothing broke that time; but a
    task file edited the same way is the tree's truth, and a sibling marked done by a sub-agent is
    a task that never runs. The task tools write it; nothing else should."""
    parts = Path(os.path.abspath(os.path.expanduser(str(p)))).parts
    return any(a == ".glyph" and b == "blueprints" for a, b in zip(parts, parts[1:]))


def _read_text(p: Path) -> str:
    """A file's text — the blocking read `FilesTool` runs in a thread, so reads in one turn overlap
    and a large read never stalls the event loop (every session and socket waits on it)."""
    return p.read_text(encoding="utf-8", errors="replace")


#: The process's umask, read once: a new file gets the mode `open()` would have given it, not
#: mkstemp's 0600. Read here because reading it means setting it, which no running thread may see.
_UMASK = os.umask(0o022)
os.umask(_UMASK)


def _write_atomic(p: Path, text: str) -> None:
    """Replace `p` with `text` whole or not at all: the text goes to a temporary file beside it,
    which then takes its place. Opening `p` itself for writing empties it first, so a write that
    raised — a lone surrogate UTF-8 cannot encode — left an empty file; on 24/10 that shape lost a
    status file no repository held. A symlink keeps pointing where it did: its target is replaced.
    The file keeps its permissions."""
    p = Path(os.path.realpath(p))
    data = text.encode("utf-8")                  # raises here, before anything on disk has moved
    if p.exists() and not os.access(p, os.W_OK):
        # Replacing needs only the folder's permission; writing needed the file's. Keep the old rule.
        raise PermissionError(13, "Permission denied", str(p))
    mode = p.stat().st_mode & 0o7777 if p.exists() else 0o666 & ~_UMASK
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=f".{p.name}.", suffix=".glyph-tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, p)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _list_dir(p: Path) -> list[str]:
    """A directory's entry names, sorted — the blocking list `FilesTool` runs in a thread."""
    return sorted(e.name for e in p.iterdir())


def _kill(proc) -> None:
    """End a subprocess this call started and no longer waits for (cancelled, or timed out)."""
    if proc is not None and proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass


#: A write to an editor-tracked file when no Fennara server is connected for its Godot folder. The
#: measured risk is Godot's reload prompt: accepting it drops the daemon. A direct write then leaves
#: unchecked code behind an editor that cannot see it (26/9 review: the 2-hour stall of task 01b).
FENNARA_DOWN = ("This Godot project is driven through its open editor (Fennara), and no Fennara "
                "connection is up for this folder right now, so the write cannot go through the "
                "editor. Writing it behind the editor's back makes Godot offer a reload, and "
                "accepting that reload drops Fennara's connection. Stop and tell the user to "
                "restart the Godot editor.")


class FilesArgs(BaseModel):
    action: Literal["read", "write", "append", "list", "edit"] = Field(..., description="File action.")
    path: str = Field(..., description="Absolute or relative file/directory path.")
    content: Optional[str] = Field(default=None, description="Content for write/append.")
    find: Optional[str] = Field(default=None, description="Exact text to replace (edit).")
    replace: Optional[str] = Field(default=None, description="Replacement text (edit).")
    start_line: Optional[int] = Field(
        default=None,
        description="Read from this line (1-based, inclusive). Use it: reading only the part you "
                    "need keeps the context window for the work instead of the file.")
    end_line: Optional[int] = Field(
        default=None,
        description="Read up to this line (1-based, inclusive). Defaults to the end of the file.")


class FilesTool(Tool):
    name = "files"
    description = ("Work with files on disk: read, write, append, list a directory, or edit "
                  "(exact find/replace). Prefer this over shell for file content. "
                  "For read, pass start_line/end_line to get just the part you need instead of the "
                  "whole file. After an edit you get the changed lines back — do NOT re-read the "
                  "file to see what happened.")
    args_model = FilesArgs

    def __init__(self):
        # Session working directory: relative paths resolve against it. Set by the engine
        # per run from the session's chosen folder (None = resolve against the process cwd).
        self.base_dir = None
        # async (path, action) -> bool. Set by the engine: asked before touching a path OUTSIDE
        # the project folder, so the agent stays in the project unless the user approves leaving it.
        self.approver = None
        #: The project's other repositories. A path inside any of them is inside the project — see
        #: `_within_base`. Empty for a single-repository project, which then behaves exactly as before.
        self.part_roots: list[str] = []
        #: Exact files that may be READ without asking although they are outside the project: what a
        #: verifier is checking — the files the run it judges wrote (engine `_verify`). Never folders,
        #: never writes.
        self.read_roots: list[str] = []
        #: A judge's files tool (engine `_wire_judge`): a secret file is never read.
        self.secrets_closed = False
        # When True, write/append/edit are refused (used by plan-mode).
        self.read_only = False
        #: A folder every write must stay inside, whatever `approver` and `part_roots` say — set by
        #: the issue desk's fix kind (agent/desk_kinds.py). The engine rewires those two after a
        #: kind's wiring, so the confinement cannot live in them.
        self.confined_to: str | None = None
        #: When True (set for branched worktree sub-agents), writes outside `_within_base` are
        #: refused outright without consulting `approver` — even when session auto-approve is on,
        #: a worktree worker must never escape its worktree and write into the main checkout.
        self.hard_write_boundary: bool = False
        #: Within `confined_to`: why a path may not be written (None = it may) — the fix kind keeps
        #: `.git/` and the files that define the repository's checks out of the Worker's reach.
        self.refuse_path = None
        #: Why, when the run is read-only for a reason other than plan mode (a research sub-agent:
        #: engine.lock_read_only). None = plan mode's own words.
        self.read_only_reason: str | None = None
        # None = not an Unreal project (no guard); True = C++ allowed; False = block C++-conversion
        # writes (*.Target.cs / *.Build.cs / Source C++). Set per run by the engine from scope.
        self.cpp_allowed = None
        # True = this is a Godot project on the Fennara backend: refuse a direct write/append/edit
        # to a file the editor tracks (.gd/.tscn/.tres/.gdshader/project.godot). A write straight to
        # disk goes behind the editor's back, so Godot offers to reload the project on its next
        # tick — and that reload drops Fennara's native-extension daemon connection. Set per run by
        # the engine from is_godot_fennara(engine, backend); False everywhere else (no guard).
        self.godot_fennara = False
        # async (godot_root, write_or_update_file args) -> the MCP result, or None when no Fennara
        # server is connected for that folder. Set by the engine on a Fennara project.
        self.fennara_write = None
        # Component boundary for this run, or None = no component scope (byte-identical to the
        # behaviour before boundaries existed). Same tri-state shape as cpp_allowed above.
        # {"ids": [...], "components": [Component, ...]} — set by the engine in _wire_sub_shell.
        # This gate is ERGONOMICS, not the enforcement: shell/python/MCP walk straight past it.
        # The real gate is the post-leaf diff verdict in engine._boundary_verdict, which judges
        # what changed rather than how it changed.
        self.component_scope = None

    def _abs_base_dir(self) -> str | None:
        """base_dir, always ABSOLUTE (expanduser + abspath). Defensive belt-and-suspenders: the
        session working_dir is normalized absolute at the source (folder picker / brief tool),
        but if a relative or '~' path ever reaches here anyway, confinement must still resolve
        and report it correctly instead of silently comparing against the wrong directory."""
        if not self.base_dir:
            return None
        return os.path.abspath(os.path.expanduser(str(self.base_dir)))

    def _resolve(self, path: str) -> Path:
        if path.startswith("res://") and self.base_dir:
            # Godot's own path form, which the model uses in a Godot project: the Godot folder, not
            # a directory literally named `res:` (26/9 review: refused twice rather than resolved).
            from glyph.project_dirs import godot_project_dirs
            base = self._abs_base_dir() or str(self.base_dir)
            dirs = godot_project_dirs(base)
            root = os.path.join(base, dirs[0][1]) if len(dirs) == 1 else base
            return Path(root) / path[len("res://"):].lstrip("/")
        p = Path(os.path.expanduser(path))
        if not p.is_absolute() and self.base_dir:
            return Path(self._abs_base_dir()) / p
        return p

    def _within_base(self, p: Path) -> bool:
        """Is this path inside THIS PROJECT — not merely inside the directory we started in.

        A project can be several repositories. The base directory is the one part the session
        starts in, so on a multi-repo project reading a sibling part raised "files read outside the
        project directory" about a directory squarely inside it. The shell approver already draws
        this line correctly (`auto_approved_dir` in agent/engine.py); this is the same correction.

        `base_dir` keeps its other job — resolving relative paths — and stays the single primary.
        Only the containment question widens. Comparison is by path boundary, never by prefix, so
        `/w/socket-old` is not inside `/w/socket`."""
        base = self._abs_base_dir()
        roots = [r for r in ([base] + list(self.part_roots or [])) if r]
        if not roots:
            return True
        rp = os.path.realpath(str(p))
        for root in roots:
            real = os.path.realpath(str(root))
            if rp == real or rp.startswith(real + os.sep):
                return True
        return False

    def _may_read(self, p: Path) -> bool:
        """`p` is one of `read_roots` — the exact files this run was handed to read."""
        rp = os.path.realpath(str(p))
        return any(rp == os.path.realpath(str(r)) for r in (self.read_roots or []) if r)

    def _is_glyph_own_code(self, p: Path) -> bool:
        return _path_is_glyph_own_code(p, self._abs_base_dir())

    def _foreign_owner(self, p: Path) -> str | None:
        """The OTHER component that owns this path, or None when it is mine, unowned, generated, or
        there is no component scope at all. Only meaningful for paths inside base_dir."""
        scope = self.component_scope
        base = self._abs_base_dir()
        if not scope or not base:
            return None
        try:
            rel = os.path.relpath(os.path.realpath(str(p)), os.path.realpath(base))
        except (ValueError, OSError):
            return None
        if rel.startswith(".."):
            return None
        from glyph.knowledge.components import is_generated, scope_violations
        comps = scope.get("components") or []
        rel = rel.replace(os.sep, "/")
        # the agent must always reach its own task tree — docs/atlas/ is not Glyph's any more (the
        # atlas that wrote it is deleted) and gets no exemption: a write there is scored like any
        # other write, into whatever the person's repository actually put there.
        if rel.startswith(".glyph/") or is_generated(rel, comps):
            return None
        bad = scope_violations([rel], comps, scope.get("ids") or [])
        return bad[0][1] if bad else None

    async def refuse_write(self, p: Path, action: str = "write", *, routed: bool = False) -> str | None:
        """Why writing `p` is refused — or None when it may be written.

        The ONE place a write into the project is judged. `run` asks it for every write/append/edit,
        and the image tool asks the registry's own FilesTool the same question, so a PNG is confined
        by exactly the rules a text file is — this run's project parts, its approver, its component
        boundary, the task tree — and the two cannot drift. (`VisionTool` is what drift looks like:
        it carries its own `_within_base`, which never learned about project parts.)"""
        if self.read_only:
            return self.read_only_reason or "plan-mode: propose a plan first (files are read-only)"
        if self.confined_to:
            root = os.path.realpath(self.confined_to)
            rp = os.path.realpath(str(p))
            if not (rp == root or rp.startswith(root + os.sep)):
                return (f"'{p}' is outside the copy this fix works in ({root}). This run may only "
                        "change files inside it.")
            why = self.refuse_path(os.path.relpath(rp, root)) if self.refuse_path else None
            if why:
                return why
        if self.cpp_allowed is False and is_cpp_conversion_path(str(p)):
            return ("This is a Blueprint Unreal project (scoped as Blueprint / no existing C++). "
                    f"Writing '{p}' would convert it to a C++ project, which can break it. Do NOT add "
                    "C++, a Source/ module, *.Build.cs or *.Target.cs here — build via the Unreal MCP "
                    "tools (Blueprints). If the user truly wants C++, they must scope the project's "
                    "technology as C++ (or both) first.")
        if not routed and self._godot_folder(p) is not None:
            # Reached only when the write could NOT go through the editor (no Fennara server is
            # connected for this folder): otherwise `run` sends it there itself.
            return (FENNARA_DOWN)
        if _is_task_tree_path(p):
            return ("This is Glyph's task tree for the plan. Glyph records each task's status itself — "
                    "after the task finishes AND its checks have run — so do not edit it, and do not "
                    "mark your own task done. Finish the work and report; that is what moves it on.")
        if self._is_glyph_own_code(p):
            return ("This is Glyph's own source code (the tool itself), NOT the user's project. Do "
                    "not read or touch it. Work only in the session's project folder and do not look "
                    "for project files outside it.")
        _owner = self._foreign_owner(p) if self._within_base(p) else None
        if _owner is not None:
            # No approval path on purpose: a boundary the agent can approve its way out of is
            # decorative, and this is the one thing the whole layer exists to prevent.
            _mine = ", ".join(f"'{i}'" for i in (self.component_scope.get("ids") or []))
            return (f"'{p}' belongs to component '{_owner}'. This task works inside {_mine}, so it "
                    f"must not write there. Solve it from your own component through '{_owner}'s "
                    f"public interface — or, if that interface is missing what you need, say so in "
                    f"your final message instead of reaching across.")
        # Stay inside the project folder. For a branched worktree sub-agent (`hard_write_boundary`),
        # writing outside the worktree is a hard refusal — auto-approve must never let a parallel
        # worker escape its worktree and pollute the main checkout.
        if not self._within_base(p):
            if self.hard_write_boundary:
                abs_base = self._abs_base_dir() or str(self.base_dir)
                return (f"'{p}' is outside the project directory (your isolated git worktree {abs_base}). "
                        "Never write to the original checkout or outside this worktree — "
                        f"use relative paths inside {abs_base}; your changes are committed "
                        "and landed automatically when you finish.")
            if self.approver is not None and not await self.approver(str(p), action):
                abs_base = self._abs_base_dir() or str(self.base_dir)
                return (f"'{p}' is outside the project directory {abs_base} and was not approved. "
                        "The path itself exists/is fine — it is simply OUTSIDE the approved project "
                        "directory, not missing or inaccessible. Work inside the project directory "
                        "instead, or ask the user to approve access outside it.")
        return None

    def _editor_root(self, p: Path) -> Path | None:
        """The Godot folder whose open editor should write `p` — when this is a Fennara project,
        `p` is a file the editor tracks, inside the project, and a writer is wired. Else None."""
        if self.fennara_write is None:
            return None
        return self._godot_folder(p)

    def _godot_folder(self, p: Path) -> Path | None:
        """The Godot folder (holding project.godot) an editor-tracked `p` inside the project is in,
        on a Fennara project. None for anything else — a `.gd` in no Godot folder is just a file."""
        if not (self.godot_fennara and is_godot_editor_path(str(p)) and self._within_base(p)):
            return None
        d = p.parent
        while True:
            if (d / "project.godot").is_file():
                return d
            if d.parent == d or not self._within_base(d.parent):
                return None
            d = d.parent

    async def _write_through_editor(self, p: Path, root: Path, args: FilesArgs) -> dict:
        """A write to a file the Godot editor tracks, made BY the editor (Fennara's
        write_or_update_file) instead of refused. The refusal cost a round trip every time and the
        model rerouted it to exactly this call — 29 times, 0 retries (26/9 review) — and this way
        the result carries Fennara's script diagnostics too."""
        res_path = "res://" + p.relative_to(root).as_posix()
        if args.action == "edit":
            if not args.find:
                return {"ok": False, "error": "edit needs find-text"}
            payload = {"file_path": res_path, "mode": "update",
                       "old_content": args.find, "new_content": args.replace or ""}
        else:
            body = args.content or ""
            if args.action == "append" and p.exists():
                body = (await asyncio.to_thread(_read_text, p)) + body
            payload = {"file_path": res_path, "mode": "write", "new_content": body}
        res = await self.fennara_write(str(root), payload)
        if res is None:
            return {"ok": False, "error": FENNARA_DOWN}
        said = str(res.get("content") or res.get("error") or "")
        return {"ok": bool(res.get("ok")) and "Status: error" not in said, "path": str(p),
                "action_done": args.action, "written_by": "the Godot editor (Fennara)",
                "editor_said": said[:4000]}

    def concurrency(self, args: FilesArgs) -> str | None:
        """"read" for a read or list that asks no one — it may run beside the turn's other reads.
        A read that would ask the person first (outside the project, or inside another component)
        runs alone: questions come one at a time, in the order the model asked them."""
        if args.action not in ("read", "list"):
            return None
        if self.approver is None:
            return "read"
        p = self._resolve(args.path)
        if not self._within_base(p) or self._foreign_owner(p) is not None:
            return None
        return "read"

    async def run(self, args: FilesArgs) -> dict:
        p = self._resolve(args.path)
        if args.action in ("write", "append", "edit"):
            root = self._editor_root(p)
            if root is not None:
                refusal = await self.refuse_write(p, args.action, routed=True)
                if refusal is not None:
                    return {"ok": False, "error": refusal}
                return await self._write_through_editor(p, root, args)
            refusal = await self.refuse_write(p, args.action)
            if refusal is not None:
                return {"ok": False, "error": refusal}
        else:
            if self.secrets_closed:
                from glyph.tools.secret_files import SECRET_REFUSAL, names_secret_file
                _secret = names_secret_file(str(p))
                if _secret:
                    return {"ok": False, "error": SECRET_REFUSAL.format(name=_secret)}
            if self._is_glyph_own_code(p):
                return {"ok": False, "error": (
                    "This is Glyph's own source code (the tool itself), NOT the user's project. Do "
                    "not read or touch it. Work only in the session's project folder and do not look "
                    "for project files outside it.")}
            # Component boundary: reading another component's internals asks first (checked only
            # inside base_dir — a path outside the project is outside every component).
            _owner = self._foreign_owner(p) if self._within_base(p) else None
            if (_owner is not None and self.approver is not None
                    and not await self.approver(str(p), args.action)):
                return {"ok": False, "error": (
                    f"'{p}' is internal to component '{_owner}' and reading it was not approved. "
                    f"Use '{_owner}'s public interface — it was given to you with this task. If it "
                    f"does not cover what you need, report that; do not work around it.")}
            # Stay inside the project folder. Touching anything outside it asks the user first.
            if not self._within_base(p) and not self._may_read(p) and self.approver is not None:
                if not await self.approver(str(p), args.action):
                    abs_base = self._abs_base_dir() or str(self.base_dir)
                    return {"ok": False, "error": (
                        f"'{p}' is outside the project directory {abs_base} and was not approved. "
                        "The path itself exists/is fine — it is simply OUTSIDE the approved project "
                        "directory, not missing or inaccessible. Work inside the project directory "
                        "instead, or ask the user to approve access outside it.")}
        try:
            if args.action == "read":
                text = await asyncio.to_thread(_read_text, p)
                if args.start_line is not None or args.end_line is not None:
                    lines = text.splitlines()
                    start = max(1, args.start_line or 1)
                    if start > len(lines):
                        return {"ok": False,
                                "error": f"start_line {start} is past the end of the file "
                                         f"({len(lines)} lines)"}
                    end = min(len(lines), args.end_line if args.end_line is not None else len(lines))
                    window = "\n".join(lines[start - 1:end])
                    return {"ok": True, "path": str(p), "content": window[:MAX_FILE],
                            "truncated": len(window) > MAX_FILE,
                            "start_line": start, "end_line": end, "total_lines": len(lines)}
                out = {"ok": True, "path": str(p), "content": text[:MAX_FILE],
                       "truncated": len(text) > MAX_FILE}
                # A capability nobody is told about does not get used. One session spent ~220k tokens
                # through a 38.4k window re-reading 21 files in full; this is where that starts.
                if len(text) > BIG_READ:
                    out["hint"] = (f"This file is {len(text)} chars. Next time pass start_line/"
                                   f"end_line to read only the part you need.")
                return out
            if args.action in ("write", "append"):
                p.parent.mkdir(parents=True, exist_ok=True)
                before = p.read_bytes() if p.is_file() else None
                if args.action == "append":
                    # Appended in place, as before: a failed append writes nothing, and a log
                    # another process appends to must not be swapped for a copy under it.
                    with p.open("a", encoding="utf-8") as fh:
                        fh.write(args.content or "")
                else:
                    _write_atomic(p, args.content or "")
                out = {"ok": True, "path": str(p), "action_done": args.action}
                if before is not None and p.read_bytes() == before:
                    out["unchanged"] = True     # the file is byte for byte what it was: nothing changed
                return out
            if args.action == "list":
                return {"ok": True, "path": str(p),
                        "entries": await asyncio.to_thread(_list_dir, p)}
            if args.action == "edit":
                text = p.read_text(encoding="utf-8")
                if not args.find or args.find not in text:
                    return {"ok": False, "error": "find-text not present in file"}
                new_text = text.replace(args.find, args.replace or "", 1)
                _write_atomic(p, new_text)
                # Hand back the changed region. Without this the only way to see what an edit did was
                # to read the whole file again — the churn that exhausts the context window.
                changed_line = text.count("\n", 0, text.index(args.find)) + 1
                lines = new_text.splitlines()
                lo = max(0, changed_line - 1 - EDIT_CONTEXT)
                hi = min(len(lines), changed_line + EDIT_CONTEXT)
                numbered = "\n".join(f"{i + 1}: {lines[i]}" for i in range(lo, hi))
                return {"ok": True, "path": str(p), "action_done": "edit",
                        "changed_line": changed_line, "changed": numbered,
                        **({"unchanged": True} if new_text == text else {})}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return {"ok": False, "error": f"unknown action: {args.action}"}


class PythonArgs(BaseModel):
    code: str = Field(..., description="Python source to execute.")
    timeout_sec: int = Field(default=30, description="Kill after this many seconds.")


class PythonTool(Tool):
    name = "python"
    description = "Execute a Python snippet and capture stdout/stderr/exit code."
    args_model = PythonArgs

    def __init__(self):
        # Set by the engine in "boss approves" mode (mirrors ShellTool).
        self.require_approval = False
        self.approver = None  # async (code) -> bool
        # Session working directory, set by the engine like shell.cwd. WITHOUT this the snippet ran
        # with no cwd at all, so every relative path in it resolved against the BACKEND PROCESS's
        # directory — Glyph's own repo — instead of the user's project. `open("notes.txt","w")`
        # silently wrote into Glyph.
        self.cwd = None
        # Computer use: the shell's GUI gate, applied to a snippet (glyph/tools/gui_commands.py).
        # Set like ShellTool's: `computer_installed` by build_registry, `gui_approver` by the engine.
        self.computer_installed = None
        self.gui_approver = None
        # glyph.agent.checkout_watch.Watch, set by the engine like ShellTool's: a snippet can change
        # the checkout as surely as a command. None = run as is.
        self.watch = None
        #: The run's session, set by the engine: where keep_copies keeps this snippet's copies.
        self.session_id: str | None = None

    async def run(self, args: PythonArgs) -> dict:
        if self.watch is None:
            return await self._run(args)
        return await self.watch.around(self.cwd, args.code, lambda: self._run(args))

    async def _run(self, args: PythonArgs) -> dict:
        from glyph.tools import gui_commands
        from glyph.tools.github_commands import GH_REFUSAL, code_gh_closing
        _gh = code_gh_closing(args.code)
        if _gh:
            return {"ok": False, "error": f"Not run ({_gh}): {GH_REFUSAL}."}
        from glyph.tools.english_check import code_message_refusal
        _lang = code_message_refusal(args.code, self.cwd)
        if _lang:
            return {"ok": False, "error": f"Not run: {_lang}"}
        said = await gui_commands.gate(gui_commands.code_drives_gui(args.code, self.cwd), args.code,
                                       computer_installed=self.computer_installed,
                                       approver=self.gui_approver)
        if said is not None:
            return {"ok": False, "error": said}
        if self.require_approval and self.approver:
            if not await self.approver(args.code):
                return {"ok": False, "error": "denied by user"}
        import sys
        from glyph.tools import keep_copies
        # The same copy a shell command gets (keep_copies.py): `open(p, 'w')` is as likely here.
        kept = await keep_copies.before(args.code, self.cwd, self.session_id)
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-c", args.code, cwd=self.cwd or None,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            async with asyncio.timeout(args.timeout_sec):
                out, err = await proc.communicate()
        except asyncio.TimeoutError:
            proc.kill()
            return {"ok": False, "error": f"timed out after {args.timeout_sec}s"}
        code = proc.returncode
        return keep_copies.say(kept, {"ok": code == 0, "exit_code": code,
                                      "stdout": out.decode(errors="replace")[:8000],
                                      "stderr": err.decode(errors="replace")[:4000]})


class VisionArgs(BaseModel):
    path: str = Field(..., description="Path to a local image file to look at.")
    question: str = Field(default="Describe this image.", description="What to ask about it.")


class VisionTool(Tool):
    name = "vision"
    description = ("Look at a local image file and answer a question about it (needs a vision "
                  "model). Returns the image to the model so it can 'see' it.")
    args_model = VisionArgs

    def __init__(self):
        # Session working dir, set by the engine (None = no project chosen). Confines which images
        # may be read, and allows Glyph's own assets WHEN the user is deliberately working on Glyph.
        self.base_dir = None
        # async (path, action) -> bool, set by the engine — the same approver the files tool uses.
        # Before this, base_dir was only consulted for the glyph-own-code check, so vision could
        # base64 ANY image on the machine into the model's context.
        self.approver = None

    def _within_base(self, p: Path) -> bool:
        if not self.base_dir:
            return True
        base = os.path.realpath(os.path.abspath(os.path.expanduser(str(self.base_dir))))
        rp = os.path.realpath(str(p))
        return rp == base or rp.startswith(base + os.sep)

    async def run(self, args: VisionArgs) -> dict:
        p = Path(os.path.expanduser(args.path))
        if not p.is_absolute() and self.base_dir:
            p = Path(os.path.abspath(os.path.expanduser(str(self.base_dir)))) / p
        if _path_is_glyph_own_code(p, self.base_dir):
            return {"ok": False, "error": ("Vision may not read Glyph's own source code or assets — "
                                           "only the user's project.")}
        if not self._within_base(p):
            if self.approver is None or not await self.approver(str(p), "read"):
                return {"ok": False, "error": (
                    f"'{p}' is outside the project directory and was not approved. Look at images "
                    f"inside the project instead.")}
        if not p.is_file():
            return {"ok": False, "error": f"no such image: {p}"}
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        return {"ok": True, "note": args.question, "screenshot_b64": b64}


class ClarifyArgs(BaseModel):
    question: str = Field(..., description="The question to ask the user before continuing.")
    options: list[str] = Field(default_factory=list, description="Optional clickable choices for the user; they can still type a different answer.")
    multi: bool = Field(default=False, description="Set true when the user may pick MULTIPLE of the options (e.g. features, integrations, platforms, target audiences). Leave false for single-choice questions (e.g. one framework, yes/no).")


class ClarifyTool(Tool):
    name = "clarify"
    description = ("Ask the person a question mid-task: it PAUSES the task and continues it with their "
                  "answer. Give `options` they can click (multi=true when several apply). When nobody "
                  "is watching it answers itself and says so; for a blocker that must reach them "
                  "regardless, fetch `escalate` with find_tool.")
    args_model = ClarifyArgs
    waits_for_human = True     # the user may be busy for hours — the question doesn't expire

    def __init__(self):
        self.asker = None  # async (question) -> str, set per run by the engine

    async def run(self, args: ClarifyArgs) -> dict:
        if self.asker is None:
            return {"ok": False, "error": "clarify is not available in this context"}
        question = (args.question or "").strip()
        if not question or MALFORMED_TOOL_CALL.search(question):
            return {"ok": False, "error": (
                "That isn't a question a person can answer — it looks like a malformed tool call. "
                "Ask a plain-language question, or carry on without one.")}
        answer = await self.asker(question, args.options, args.multi)
        return {"ok": True, "question": question, "answer": answer}


class EscalateArgs(BaseModel):
    title: str = Field(..., description="Short headline for what requires the user's attention.")
    detail: str = Field(default="", description="Additional details (optional).")


class EscalateTool(Tool):
    name = "escalate"
    description = ("Alert the user: use this when something requires THEIR attention — a decision "
                   "only they can make, a blocker, or an important finding. The message lands in "
                   "their inbox (does not interrupt you). Use sparingly, only for things that truly matter.")
    args_model = EscalateArgs

    def __init__(self):
        self.notifier = None  # async (title, detail) -> None, set per run by the engine

    async def run(self, args: EscalateArgs) -> dict:
        if self.notifier is None:
            return {"ok": False, "error": "escalation is not available in this context"}
        await self.notifier(args.title, args.detail)
        return {"ok": True, "escalated": args.title}


class DelegateArgs(BaseModel):
    # A list, always — even for one task. A local model asks for one tool per reply almost always
    # (45 of ~990 replies had more), so "call delegate several times in one reply" never happened.
    # A list in one call is what makes sub-agents run at the same time: the loop splits it into one
    # call per task. While a single `task` sat beside the list, the model took it every time, and a
    # four-repository review ran its sub-agents one after another — on 26/9 and again on 9/10.
    # Since 9/10 the list is no longer what makes them parallel — the background is (each call
    # returns at once, agent/background.py); the list stays as the one shape.
    tasks: list[str] = Field(..., description=(
        "The subtasks, one fresh sub-agent each (its own context). Always a list, even for one. "
        "Each starts at once in the background; its report arrives later as a message."))
    playbook: Optional[str] = Field(
        default=None,
        description="Optional mode that shapes how the sub-agent works. One of: "
                    "'implement' (write code), 'research' (investigate/web), "
                    "'review' (check/verify) or 'design' (UI/UX). Omit for a plain sub-agent.")

    @model_validator(mode="before")
    @classmethod
    def _single_task_joins_the_list(cls, data):
        """A call in the old single form (`task`) — from a model that remembers it, or a history
        written before 9/10 — still runs: its task goes first in the list. The schema never shows it.
        So does `tasks` written as one string: a list of that one task (or the list it spells, when
        the string is a JSON list). Session 9d8674e1 sent it twice in one run, and each refused
        call cost the model a whole round. A list item that spells a JSON list is those tasks too:
        session 6bacac55 sent three as one item, and one sub-agent started. So is an item written
        as an object (`{"playbook", "tasks"}`), with its playbook: one call has one, so objects
        that name different ones are refused (the loop's split gives each its own call)."""
        if isinstance(data, dict) and isinstance(data.get("tasks"), (str, list)):
            items = task_items(data["tasks"], data.get("playbook"))
            playbooks = {pb for _, pb in items}
            if len(playbooks) > 1:
                named = ", ".join(sorted(pb or "none" for pb in playbooks))
                raise ValueError(f"these tasks name different playbooks ({named}); one delegate "
                                 "call has one playbook — send one call per playbook")
            data = {**data, "tasks": [t for t, _ in items]}
            if playbooks and None not in playbooks:
                data["playbook"] = playbooks.pop()
        if isinstance(data, dict) and "task" in data:
            data = dict(data)
            task = data.pop("task")
            if isinstance(task, str) and task.strip():
                rest = data.get("tasks")
                data["tasks"] = [task] + (list(rest) if isinstance(rest, list) else [])
        return data


def tasks_as_list(text: str) -> list[str]:
    """`tasks` a model wrote as one string: the list it spells when it is a JSON list of strings,
    else a list of that one task. Raw newlines inside its strings are read as newlines
    (`strict=False`): session 6bacac55 wrote them, and the whole list became one task."""
    if text.strip().startswith("["):
        try:
            spelled = json.loads(text, strict=False)
        except ValueError:
            spelled = None
        if isinstance(spelled, list) and all(isinstance(t, str) for t in spelled) \
                and any(t.strip() for t in spelled):
            return spelled
    return [text]


def task_items(tasks, playbook=None) -> list[tuple[object, str | None]]:
    """(task, playbook) for each task `tasks` stands for. A string is read by `tasks_as_list`, and
    so is each string in a list; an object in the list (`{"playbook", "tasks"}` or `{"task"}`) is its
    own tasks, with its playbook or else the call's (session 6bacac55, 2026-10-15). Anything else
    is kept as it came, for validation to report."""
    if isinstance(tasks, str):
        return [(t, playbook) for t in tasks_as_list(tasks)]
    if not isinstance(tasks, list):
        return [(tasks, playbook)]
    out: list[tuple[object, str | None]] = []
    for item in tasks:
        if isinstance(item, str):
            out += [(t, playbook) for t in tasks_as_list(item)]
        elif isinstance(item, dict) and ("task" in item or "tasks" in item):
            own = item.get("playbook")
            own = own if isinstance(own, str) and own.strip() else playbook
            inner = item.get("tasks")
            inner = [inner] if isinstance(inner, str) else (inner if isinstance(inner, list) else [])
            if "task" in item:
                inner = [item["task"]] + inner
            out += task_items(inner, own)
        else:
            out.append((item, playbook))
    return out


def expand_tasks(tasks):
    """`tasks` as the list of tasks it stands for (`task_items`), without their playbooks. Anything
    but a string or a list is returned as it came, for validation to report."""
    if isinstance(tasks, (str, list)):
        return [t for t, _ in task_items(tasks)]
    return tasks


class DelegateTool(Tool):
    name = "delegate"
    # Carries what was the `orchestrator` contributor (_ORCHESTRATOR_DIRECTIVE): the guidance
    # arrives with the tool it is about, and costs nothing in a run that has no delegate.
    description = ("Hand a self-contained subtask to a fresh sub-agent with its own context. It "
                  "starts at once in the BACKGROUND and returns immediately; its report arrives "
                  "later tagged [Glyph · subagent_report]. Start independent pieces together in "
                  "`tasks` or one call per reply, then keep working on untouched files or end your "
                  "reply to wait (never poll the filesystem). Writing sub-agents run in isolated "
                  "git worktrees: pass relative paths and checks independent of sibling workers. "
                  "Do small tasks yourself. Pick the matching `playbook`, compile results into one "
                  "answer, and verify each report with the cheapest check that would fail if wrong.")
    args_model = DelegateArgs
    # The sub-agent runs to completion, as the description above promises. Its bound is its own
    # step cap, not a wall clock: both delegated reviewers on a real four-repo review were cut
    # off at exactly 180s and the orchestrator did the whole job itself instead.
    runs_a_subagent = True

    def __init__(self):
        self.runner = None  # async (task, playbook) -> str, set per run by the engine
        # () -> bool, set per run by the engine: whether a writing sub-agent may run on a branch of
        # its own RIGHT NOW (`worktrees.branching_blocker` finds nothing — a git checkout, clean,
        # one repository). Asked when a turn is judged, not once per run: the tree the orchestrator
        # itself just edited is dirty, and a worktree off HEAD would not see that work. None → never.
        self.branching = None
        # Its answer for the turn being judged (`prime_turn`), or None outside one.
        self._turn_branching: bool | None = None
        # The ModelServer its sub-agents call, set per run by the engine; None → the orchestrator's
        # own. The loop sizes its background width from it (`model_servers.background_width`).
        self.subagent_server = None
        self.subagent_model = ""
        # (task text) -> the run's repositories it names, set per run by the engine; None → not
        # known. A background review waits only for the writers in one of its own (agent/background.py).
        self.repos_of = None

    async def prime_turn(self) -> None:
        """Ask `branching` once for the turn, in a thread: it runs git, and on the event loop a large
        repository's `git status` stalled everything else — once per writer call."""
        if self.branching is None:
            return
        try:
            self._turn_branching = bool(await asyncio.to_thread(self.branching))
        except Exception:                   # noqa: BLE001 — a check that cannot answer is a no
            self._turn_branching = False

    def end_turn(self) -> None:
        self._turn_branching = None

    def is_read_only(self, args: DelegateArgs) -> bool:
        """Whether this call's sub-agent can only read — its playbook is one of
        `playbooks.READ_ONLY_PLAYBOOKS`, whose registry the engine builds without a way to write.
        The loop runs a turn made only of such calls at the same time (bounded by the server)."""
        from glyph.agent.playbooks import is_read_only_playbook
        return is_read_only_playbook(args.playbook)

    def concurrency(self, args: DelegateArgs) -> str | None:
        """How this call may run beside others in one turn: "read" — it only reads, in the
        checkout (`research`); "branch" — it writes, on its own branch in its own worktree, landed
        in the order asked (`implement`/`design`, and only while `branching` says yes); None — it
        runs alone, and so does the whole turn (`review` runs the tests and expects to see what an
        implement beside it wrote; a plain sub-agent may do anything)."""
        from glyph.agent.playbooks import BRANCHING_PLAYBOOKS, is_read_only_playbook
        if is_read_only_playbook(args.playbook):
            return "read"
        name = (args.playbook or "").strip().lower()
        if name == "review":
            # Beside other reviews and reads it runs at once. Beside a writer it still does not:
            # it runs the tests and must see what that writer lands (the loop keeps that turn in
            # order). Two reviews of the SAME repository running its tests at once is the price.
            return "review"
        if name in BRANCHING_PLAYBOOKS and self.branching is not None:
            if self._turn_branching is not None:
                return "branch" if self._turn_branching else None
            try:
                return "branch" if self.branching() else None
            except Exception:           # noqa: BLE001 — a check that cannot answer is a no
                return None
        return None

    async def run(self, args: DelegateArgs) -> dict:
        if self.runner is None:
            return {"ok": False, "error": "delegation is not available in this context"}
        todo = [t for t in args.tasks if t and t.strip()]
        if not todo:
            return {"ok": False, "error": "delegate needs at least one task in `tasks`"}
        if len(todo) > 1:
            # Reached only where the loop did not split the list (it does, into calls that run at
            # once): each task then runs in turn, and every result comes back.
            results = [await self.run(DelegateArgs(tasks=[t], playbook=args.playbook)) for t in todo]
            return {"ok": all(r.get("ok") for r in results), "results": results}
        task = todo[0]
        # A branch call's landing slot (set by the loop in this call's own task). The runner takes
        # it; this reference is kept so the result can name the branch the runner set on it.
        from glyph.agent.worktrees import landing_slot
        slot = landing_slot()
        result = await self.runner(task, args.playbook)
        out = {"ok": True, "task": task, "playbook": args.playbook, "result": result}
        if slot is not None and slot.branch:
            out["branch"] = slot.branch
        return out


class SkillsArgs(BaseModel):
    action: Literal["list", "load"] = Field(
        ..., description="'list' to see available skills (name + description); 'load' to pull "
                         "one skill's full procedure into context.")
    query: Optional[str] = Field(
        default=None, description="Optional filter for 'list' (matches name/description).")
    name: Optional[str] = Field(default=None, description="Skill name for 'load'.")


class SkillsTool(Tool):
    name = "skills"
    description = ("Find and load reusable skill procedures ON DEMAND. Skills are NOT loaded by "
                  "default, so the context stays lean. action=list (optional query) shows what's "
                  "available (name + one-line description); action=load (name) returns a skill's "
                  "full procedure. Before a substantial task, list to see if a known procedure "
                  "applies, then load the relevant one(s).")
    args_model = SkillsArgs

    def __init__(self):
        self.store = None        # set per run by the engine
        self.disabled = set()    # disabled skill names
        self.on_load = None      # optional callback(skill) for touch + live event
        self.registry = None     # the run's registry: a loaded body's cited tools are shown

    def _skills(self):
        return [s for s in self.store.list_skills() if s.name not in self.disabled]

    def concurrency(self, args: SkillsArgs) -> str | None:
        """"read" for `list`, which only reads. `load` runs alone: it changes the run's shown tools
        (`activate_tools`) and fires `on_load`."""
        return "read" if args.action == "list" else None

    async def run(self, args: SkillsArgs) -> dict:
        if self.store is None:
            return {"ok": False, "error": "skills are not available in this context"}
        if args.action == "list":
            q = (args.query or "").lower().strip()
            items = [{"name": s.name, "tier": s.tier, "description": s.description}
                     for s in self._skills()
                     if not q or q in s.name.lower() or q in s.description.lower()]
            return {"ok": True, "skills": items}
        if args.action == "load":
            want = (args.name or "").lower().strip()
            for s in self._skills():
                if s.name.lower() == want:
                    if self.on_load:
                        self.on_load(s)
                    out = {"ok": True, "name": s.name, "tier": s.tier,
                           "description": s.description, "body": s.body}
                    # The procedure now in the run names tools; the run is shown them.
                    if self.registry is not None and hasattr(self.registry, "activate_tools"):
                        from glyph.agent.manifest import cited_tools
                        shown = self.registry.activate_tools(cited_tools(s.body, self.registry))
                        if shown:
                            out["tools_now_available"] = shown
                    return out
            return {"ok": False, "error": f"no skill named {args.name!r} — use action=list"}
        return {"ok": False, "error": f"unknown action: {args.action}"}


class FindToolArgs(BaseModel):
    query: str = Field(..., description="The job, in a few words "
                                        "(e.g. 'open a web page', 'search github issues').")


#: Words that say nothing about which tool a job needs — matching on them ranks every tool alike.
_FIND_STOPWORDS = frozenset(
    "a an and are as at be by can do for from get i in into is it me my of on or so that the "
    "this to use want with you your need needs tool tools".split())


def _find_words(text: str) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", (text or "").lower())
            if len(w) > 1 and w not in _FIND_STOPWORDS}


def _word_hits(query: set[str], words: set[str]) -> int:
    """Query words found among `words`; a stem of four letters or more counts ('browse' finds
    'browser', 'opens' finds 'open') — a small model rarely names a job in the tool's own form."""
    hits = 0
    for q in query:
        if q in words or (len(q) >= 4 and any(
                len(w) >= 4 and (w.startswith(q) or q.startswith(w)) for w in words)):
            hits += 1
    return hits


class FindToolTool(Tool):
    """The fourth kernel tool (docs/harness.md, the tool protocol): everything outside a run's core
    is fetched when needed. It matches the job against the HIDDEN tools' names and descriptions and
    exposes the best few, so their schemas are in the next turn's list (and grammar).

    Its own description names every hidden tool — by name only, on one line — so the model knows
    what exists without paying for a single schema it does not use. It is a property because the
    hidden set shrinks during a run; the loop rebuilds the schemas when the registry's revision
    moves, and this is read again then."""
    name = "find_tool"
    args_model = FindToolArgs
    MAX_LOADED = 4

    def __init__(self, registry=None):
        self.registry = registry

    @property
    def description(self) -> str:
        hidden = _hidden_listing(self.registry.hidden()) if self.registry is not None else []
        text = ("Get a tool not listed yet: describe the job briefly; the best matches are yours "
                "from your next step.")
        return text + (" Available on request: " + ", ".join(hidden) + "." if hidden else "")

    async def run(self, args: FindToolArgs) -> dict:
        if self.registry is None:
            return {"ok": False, "error": "no tools to find in this context", "available": []}
        hidden = self.registry.hidden()
        best = _rank_tools(args.query, hidden)[: self.MAX_LOADED]
        if not best:
            # Each with its first sentence: by name alone a model picks the word that sounds right
            # ("opret opgaverne" → task_write, a plan to execute, over the work list).
            return {"ok": False,
                    "available": [{"name": t.name, "description": _first_sentence(t.description, 140)}
                                  for t in hidden],
                    "error": f"no hidden tool matches {args.query!r} — pick one from `available` by "
                             "what it does, or try other words"}
        # A found tool whose first sentence points to another hidden one ("…those go to
        # propose_improvements") brings it along: the pointer is how the model chooses, and a choice
        # between a loaded tool and a hidden one is no choice (2026-10-14: to-dos became a plan).
        names = {t.name for t in best}
        by_name = {t.name: t for t in hidden}
        for t in list(best):
            # A reference, not a word: a `backticked` name or one with an underscore ("search" in
            # "Search the code" is English).
            for a, b in re.findall(r"`([a-z][a-z0-9_]*)`|\b([a-z][a-z0-9]*_[a-z0-9_]+)\b",
                                   _first_sentence(t.description)):
                other = a or b
                if other in by_name and other not in names:
                    best.append(by_name[other])
                    names.add(other)
        self.registry.activate_tools([t.name for t in best])
        return {"ok": True, "loaded": [{"name": t.name, "description": _first_sentence(t.description)}
                                       for t in best]}


def _hidden_listing(tools) -> list[str]:
    """The hidden tools as find_tool's description names them: a built-in tool by its name, a
    connected MCP server's tools as ONE entry with a count ("fennara: 12 tools"). One project's
    editor server brought dozens of names into every prompt that carried this description; the
    server's name says what it is for, and a query for the job still finds the tool itself."""
    names: list[str] = []
    servers: dict[str, int] = {}
    for t in tools:
        server = getattr(t, "_server", None)
        if server and getattr(t, "_tool_name", None):     # an MCP adapter (glyph.mcp.adapter)
            servers[server] = servers.get(server, 0) + 1
        else:
            names.append(t.name)
    return names + [f"{srv}: {n} tool{'s' if n != 1 else ''}" for srv, n in servers.items()]


#: Verbs so generic that a tool NAME containing one says nothing about the job ("run python code"
#: is not a request for plan_run). They still count toward a description match, weighted by rarity.
_GENERIC_NAME_WORDS = frozenset({"run", "make", "get", "set", "open", "find", "show", "look", "file",
                                 "ask"})


def _name_tier(raw_query: str, query: set[str], name: str) -> tuple[int, int]:
    """(tier, parts): tier 3 when the query's words cover EVERY part of a multi-part name, in any
    order ("search code" → code_search); 2 when the query names a one-part tool ("search github
    issues" → github); 1 when a word of the query is a part of its name ("find code" →
    code_search), else 0; `parts` is how many query words are parts of the name.

    Tier 3 above tier 2: "search code" names `search` exactly AND names both parts of
    `code_search`, and the fuller match is the more specific one."""
    name = name.lower()
    name_parts = {p for p in name.split("_") if p}
    # Every query word counts here, the generic ones too: "run the plan" covers both parts of
    # plan_run, which is as specific as a query gets.
    all_words = _find_words(raw_query) | {w for w in re.split(r"[^a-z0-9]+", raw_query) if w}
    if len(name_parts) > 1 and all(
            any(q == p or q == p + "s" or q.rstrip("s") == p for q in all_words) for p in name_parts):
        return 3, len(name_parts)
    if re.search(rf"\b({re.escape(name)}|{re.escape(name.replace('_', ' '))})\b", raw_query):
        return 2, 1
    # A plural, or a stem of five letters or more ("browse" → browser); four is too short to trust
    # ("find" is not findings, "app" is not approval).
    parts = sum(1 for q in query - _GENERIC_NAME_WORDS
                if q in name_parts or q + "s" in name_parts or q.rstrip("s") in name_parts
                or (len(q) >= 5 and any(p.startswith(q) for p in name_parts)))
    return (1 if parts else 0), parts


def _rank_tools(raw_query: str, tools) -> list:
    """The hidden tools worth exposing for a query, best first.

    Measured before this ranking: every query filled all four slots with whatever shared one
    incidental word ("open a web page" loaded browser, search, github and preview — 2,713 tokens;
    "find code in the project" pulled in browser and propose_improvements). So:
      - a NAME hit outranks any description-only match, and when there is one, only the best tier
        of name hit is considered (naming a tool beats sharing a word with its name);
      - a description word counts by its rarity among the candidates ("page" says more than "use");
      - only matches scoring at least half the best score are kept."""
    raw = " ".join((raw_query or "").lower().split())
    query = _find_words(raw)
    words = [(t, _find_words(t.description)) for t in tools]
    df = {q: sum(1 for _, w in words if _word_hits({q}, w)) for q in query}
    rows = []
    for i, (tool, w) in enumerate(words):
        desc = sum(1.0 / df[q] for q in query if df[q] and _word_hits({q}, w))
        tier, parts = _name_tier(raw, query, tool.name)
        if tier or desc:
            rows.append((tier, 2 * parts + desc, i, tool))
    if not rows:
        return []
    best_tier = max(r[0] for r in rows)
    rows = [r for r in rows if r[0] == best_tier]
    top = max(r[1] for r in rows)
    kept = sorted((r for r in rows if r[1] * 2 >= top), key=lambda r: (-r[1], r[2]))
    return [r[3] for r in kept]


def _first_sentence(text: str, limit: int = 200) -> str:
    """Enough to choose between the loaded tools; the full schema is in the next turn anyway."""
    text = " ".join((text or "").split())
    m = re.search(r"(?<=[.!?])\s", text)
    head = text[: m.start()] if m else text
    return head if len(head) <= limit else head[: limit - 1].rstrip() + "…"


class BriefArgs(BaseModel):
    text: str = Field(..., description="The authoritative project facts the whole task must build "
                      "on — names, address, services, hours, tone, etc. Every delegated sub-agent "
                      "gets this; they have NO other access to your research.")
    project_dir: str | None = Field(default=None, description="Optional project folder to create "
                                    "and use as the working directory for this session.")


class BriefTool(Tool):
    name = "brief"
    description = ("Record the authoritative project brief — the concrete facts the task must be "
                   "built on. Set this once after research and BEFORE building/delegating: every "
                   "sub-agent receives it, so it must carry every fact they need. Optionally set "
                   "project_dir to establish a named project folder.")
    args_model = BriefArgs

    def __init__(self):
        self.db = None
        self.session_id = None
        self.shell = None   # optional: set per run so project_dir updates the live cwd
        self.files = None

    async def run(self, args: BriefArgs) -> dict:
        if self.db is None or not self.session_id:
            return {"ok": False, "error": "brief is not available in this context"}
        await self.db.set_session_brief(self.session_id, args.text)
        out = {"ok": True, "saved": True}
        if args.project_dir:
            session = await self.db.get_session(self.session_id)
            existing_wd = (session or {}).get("working_dir") or ""
            if existing_wd:
                # The session already has a working directory (e.g. chosen via the folder
                # picker, stored ABSOLUTE). A bare/relative project_dir here (models often pass
                # just a basename) must NOT clobber it with a path that resolves somewhere else
                # entirely — that corrupted the real project dir before. Keep it untouched.
                out["project_dir"] = existing_wd
                out["note"] = f"working_dir already set to {existing_wd!r}; project_dir ignored"
                self._put_brief_in_project(existing_wd, args.text)
                return out
            # No working_dir yet: this brief call establishes it — normalize the SAME way the
            # folder picker does (expanduser + abspath) so a bare name or '~' path is stored
            # absolute, never relative to the backend's own cwd.
            project_dir = resolve_working_dir(args.project_dir)
            try:
                os.makedirs(project_dir, exist_ok=True)
            except OSError as e:
                return {"ok": False, "error": f"could not create project folder {project_dir}: {e}"}
            await self.db.set_session_working_dir(self.session_id, project_dir)
            if self.shell is not None:
                self.shell.cwd = project_dir
            if self.files is not None:
                self.files.base_dir = project_dir
            glyph_dir = os.path.join(project_dir, ".glyph")
            os.makedirs(glyph_dir, exist_ok=True)
            with open(os.path.join(glyph_dir, "brief.md"), "w", encoding="utf-8") as f:
                f.write("# Project brief\n\n" + args.text.strip() + "\n")
            out["project_dir"] = project_dir
        # LAST, not first. The early version wrote the file before `project_dir` had established the
        # working directory, so on a fresh session — the flow a new project actually takes — it
        # landed in the neutral workspace. Verified on the live install, which was holding
        # ~/.glyph/workspace/BRIEF.md describing a bakery from a probe run. That is worse than no
        # file: `read_brief` prefers a file over the stored row, so a later session pointed at that
        # folder would be built against someone else's goal.
        self._put_brief_in_project(
            out.get("project_dir")
            or getattr(getattr(self, "files", None), "base_dir", None)
            or getattr(getattr(self, "shell", None), "cwd", None),
            args.text)
        return out

    def _put_brief_in_project(self, work_dir, text: str) -> None:
        """Where a person can read and edit it. Never fatal — the store keeps the brief."""
        try:
            from glyph.knowledge.brief import write_brief
            write_brief(work_dir, text)
        except Exception:
            pass


class RecallArgs(BaseModel):
    id: str = Field(..., description="The recall id shown at the end of a trimmed tool result, "
                                     "e.g. recall(id=\"abc123\").")
    offset: int = Field(default=0, description="Start position in the stored output. Use the "
                                               "next_offset from a previous recall to read on.")


class RecallTool(Tool):
    name = "recall"
    description = ("Read more of an older tool result that was shown trimmed. Returns the next CHUNK "
                  "from the stored output — pass the returned next_offset to continue. Ask for what "
                  "you actually need: re-reading a whole large file fills the context again.")
    args_model = RecallArgs

    def __init__(self):
        self.store = {}          # id -> {"summary": str, "result": dict}; set per run by run_agent
        self.db = None           # optional cross-run fallback (set by the engine)
        self.session_id = None   # optional cross-run scope (set by the engine)

    def concurrency(self, args: RecallArgs) -> str | None:
        """"read": reads the run's store or the database — it may run beside other reads."""
        return "read"

    #: One chunk per call. Returning the WHOLE stored result is what made recall dangerous: a trimmed
    #: 38k-character read told the model to recall it, and the full text came straight back in — so the
    #: context then held BOTH copies. A bounded chunk plus an offset gives the model what it needs
    #: without undoing the trim that saved the run. ~6k tokens a call (24,000 characters) is near what
    #: Claude Code's Read returns; at 6,000 a 200k result took 33 calls to read back.
    CHUNK = 24_000

    def _chunk(self, payload: str, offset: int, rid: str) -> dict:
        offset = max(0, int(offset or 0))
        part = payload[offset:offset + self.CHUNK]
        out = {"ok": True, "id": rid, "offset": offset, "total_chars": len(payload), "content": part}
        if offset + len(part) < len(payload):
            out["next_offset"] = offset + len(part)
            out["note"] = (f"Showing {offset:,}–{offset + len(part):,} of {len(payload):,} characters. "
                           f'Call recall(id="{rid}", offset={out["next_offset"]}) for more.')
        return out

    async def run(self, args: RecallArgs) -> dict:
        entry = self.store.get(args.id)
        if entry is not None:
            payload = entry["result"]
            if not isinstance(payload, str):
                payload = json.dumps(payload, ensure_ascii=False)
            return self._chunk(payload, args.offset, args.id)
        # Fallback: a result from an earlier completed run in the SAME session (durably stored
        # in tool_events). Scoped by session_id so ids from other sessions can't be recalled.
        if self.db is not None and self.session_id is not None:
            row = await self.db.get_tool_event(args.id)
            if row is not None and row.get("session_id") == self.session_id:
                try:
                    # Stored with json.dumps' default, so every non-ASCII character is an escape
                    # there; read back, the model must see what the run saw (see loop.py).
                    payload = row["result_json"] or ""
                    try:
                        payload = json.dumps(json.loads(payload), ensure_ascii=False)
                    except ValueError:
                        pass
                    return self._chunk(payload, args.offset, args.id)
                except Exception:
                    pass
        return {"ok": False, "error": f"no stored result with id {args.id!r}"}


class DelegationReadArgs(BaseModel):
    id: str = Field(..., description="The delegation id named at the end of a truncated delegate "
                                     "result.")
    offset: int = Field(default=0, description="Start position in the stored result. Pass the "
                                               "next_offset from a previous call to read on.")


class DelegationReadTool(Tool):
    name = "delegation_read"
    description = ("Read the FULL answer of an earlier task whose summary was cut short. Two places "
                  "hand you an id: `delegate` returns the head plus one, and the orientation brief "
                  "at the top of a plan task marks each cut summary with the id of the task that "
                  "wrote it. Call this with that id when you need what the summary left out — it is "
                  "far cheaper than working the same thing out again from the files. Returns one "
                  "chunk; pass the returned next_offset to continue.")
    args_model = DelegationReadArgs

    CHUNK = 24_000      # as RecallTool's: ~6k tokens a call

    def __init__(self):
        self.db = None           # set per run by the engine
        self.session_id = None   # scope: a delegation of ANOTHER session is not readable

    def concurrency(self, args: DelegationReadArgs) -> str | None:
        """"read": reads a stored delegation from the database — it may run beside other reads."""
        return "read"

    async def run(self, args: DelegationReadArgs) -> dict:
        if self.db is None or self.session_id is None:
            return {"ok": False, "error": "delegation results are not available in this context"}
        row = await self.db.get_delegation(args.id)
        if row is None or row.get("session_id") != self.session_id:
            return {"ok": False, "error": f"no delegation {args.id!r} in this session"}
        payload = row.get("result") or ""
        offset = max(0, int(args.offset or 0))
        part = payload[offset:offset + self.CHUNK]
        out = {"ok": True, "id": args.id, "task": row.get("task") or "",
               "status": row.get("status") or "", "offset": offset,
               "total_chars": len(payload), "content": part}
        if offset + len(part) < len(payload):
            out["next_offset"] = offset + len(part)
        return out


class CodeSearchArgs(BaseModel):
    pattern: str = Field(..., description="Regex/text to search for across the project's files.")
    path: Optional[str] = Field(default=None, description="Optional subdir/file (relative to the "
                                                          "working folder) to limit the search to.")
    glob: Optional[str] = Field(default=None, description="Optional glob to restrict files, e.g. '*.ts'.")
    max_results: int = Field(default=40, description="Max matching lines to return (1–200).")


#: Never searched when ripgrep is missing, ignored or not: build output and installed dependencies.
_SEARCH_SKIP_DIRS = (".git", "node_modules", ".venv", "dist", "build", ".build", "__pycache__")


class CodeSearchTool(Tool):
    name = "code_search"
    description = ("Fast keyword/regex search across the project's files (ripgrep). Find WHERE a "
                  "symbol/string/pattern appears — returns file:line matches. Use this to locate "
                  "code in large projects instead of listing/reading whole directories, then open "
                  "the few relevant files with 'files'. Respects .gitignore; skips binaries, "
                  ".git and node_modules.")
    args_model = CodeSearchArgs

    #: How long one search may run before it is given up on (and its ripgrep killed).
    TIMEOUT_S: float = 20

    def __init__(self):
        self.cwd = None  # session working dir, set by the engine (like shell.cwd)
        # The project's other repositories (FilesTool.part_roots): a search may be pointed at one by
        # its absolute path. A project can be several repositories side by side, and a verifier that
        # could only search the session's folder could not find work done in a sibling.
        self.part_roots: list[str] = []
        # Component boundary, or None for no scope (see FilesTool.component_scope). When set, the
        # search roots become the task's own paths, so the model stops finding — and then reading —
        # code it has no business in.
        self.component_scope = None

    def concurrency(self, args: CodeSearchArgs) -> str | None:
        """"read": a ripgrep over the project — it may run beside the turn's other reads."""
        return "read"

    def _roots(self, requested: str | None) -> list[str]:
        scope = self.component_scope
        owned: list[str] = []
        if scope:
            mine = set(scope.get("ids") or [])
            owned = [p for c in (scope.get("components") or []) if c.id in mine for p in c.paths]
        if not requested:
            return owned or ["."]
        # A requested path is only honoured when it sits inside the scope; otherwise the scope wins.
        if not owned:
            return [requested]
        from glyph.knowledge.components import norm_path, path_matches
        req = norm_path(requested)
        if any(path_matches(req, p) or path_matches(p, req) for p in owned):
            return [requested]
        return owned

    def _live_roots(self, roots: list[str]) -> tuple[list[str], list[str]]:
        """Split search roots into those that exist on disk and those that do not.

        `res://camera` and `camera` are the same directory: the first is how Godot writes it and how
        it reaches the component manifest, the second is the only one the filesystem answers to. The
        scheme is stripped rather than special-cased per engine — any `scheme://` prefix on a
        project-relative path is a naming convention, not a location."""
        live, dead = [], []
        godot = None
        for r in roots:
            raw = (r or "").strip()
            cleaned = re.sub(r"^[a-z][a-z0-9+.-]*://", "", raw) or "."
            if raw.startswith("res://"):
                # `res://` is the GODOT folder, which may be one below the working directory — asked
                # there first, or a bare `res://` searched the whole repository and `res://scripts`
                # found the repository's own scripts/.
                if godot is None:
                    from glyph.project_dirs import godot_project_dirs
                    godot = [sub for sub, _ in godot_project_dirs(str(self.cwd)) if sub]
                under = [(g if cleaned == "." else f"{g}/{cleaned}") for g in godot
                         if os.path.exists(os.path.join(str(self.cwd), g, cleaned))]
                if under:
                    live.extend(under)
                    continue
            if os.path.exists(os.path.join(str(self.cwd), cleaned)):
                live.append(cleaned)
                continue
            dead.append(r)
        return live, dead

    async def run(self, args: CodeSearchArgs) -> dict:
        if not self.cwd:
            return {"ok": False, "error": "Choose a working directory for the session first — "
                                          "code_search searches within it."}
        n = max(1, min(args.max_results, 200))
        # `path` reaches ripgrep as a search root. Without this it accepted absolute paths and
        # '..' segments, so a search could read outside the working directory entirely — a real
        # escape independent of components.
        requested = (args.path or "").strip()
        if requested:
            base = os.path.realpath(str(self.cwd))
            candidate = os.path.realpath(os.path.join(base, os.path.expanduser(requested)))
            inside = [base] + [os.path.realpath(str(r)) for r in (self.part_roots or []) if r]
            if not any(candidate == r or candidate.startswith(r.rstrip(os.sep) + os.sep)
                       for r in inside):
                return {"ok": False, "error": (
                    f"'{requested}' is outside the working directory. Search within the project.")}
        targets, dead = self._live_roots(self._roots(requested or None))
        if not targets:
            # The defect this replaces: dead roots went to grep, which said "No such file or
            # directory", and twelve other calls came back ok:true with zero matches about a
            # codebase where the code was right there. A search that never ran must never report
            # an empty result — that is a confident, false answer about the project.
            return {"ok": False, "error": (
                "none of the search roots exist on disk: " + ", ".join(dead[:6])
                + ". These come from the component manifest; a Godot manifest stores `res://` paths, "
                  "which are engine resource paths, not folders.")}
        _shown = None                   # (git grep) its paths → the ones ripgrep would print
        rg = shutil.which("rg")
        if rg:
            cmd = [rg, "--line-number", "--no-heading", "--color=never", "--smart-case",
                   "--max-columns=300", "-e", args.pattern]
            if args.glob:
                cmd += ["--glob", args.glob]
            cmd += ["--", *targets]
        elif shutil.which("git"):
            # Without ripgrep, git's own grep: it honours .gitignore as ripgrep does. `grep -r`
            # read acme-api's ignored storage/ (1.8 GB, ~20,000 debugbar files) and vendor/,
            # and timed out at 20 s (session cf3b2853, 2026-11-14). `--no-index` because the folder
            # is often several repositories and not one, and each one's .gitignore still applies.
            # The same regex and case rule as the grep branch below.
            # It searches only below the directory it runs in, and a project's other parts sit beside
            # the working directory, so it runs from the roots' common parent. The paths it prints are
            # turned back into what ripgrep would have printed (`_shown`).
            smart = [] if any(c.isupper() for c in args.pattern) else ["-i"]
            base = os.path.realpath(str(self.cwd))
            absolute = [os.path.realpath(os.path.join(base, t)) for t in targets]
            common = os.path.commonpath([a if os.path.isdir(a) else os.path.dirname(a)
                                         for a in absolute])
            paths = [os.path.relpath(a, common) for a in absolute]
            if args.glob:
                paths = [f"{p.rstrip('/')}/{args.glob}" if os.path.isdir(os.path.join(common, p))
                         else p for p in paths]
            cmd = [shutil.which("git"), "-C", common, "grep", "--no-index", "--exclude-standard",
                   "-nIE", *smart, "-e", args.pattern, "--", *paths,
                   *(f":(exclude,glob)**/{d}/**" for d in _SEARCH_SKIP_DIRS)]

            def _shown(f: str, common=common, base=base) -> str:
                full = os.path.join(common, f)
                rel = os.path.relpath(full, base)
                return full if rel.startswith("..") else rel
        else:
            grep = shutil.which("grep")
            if not grep:
                return {"ok": False, "error": "neither ripgrep ('rg') nor grep is available"}
            # The same regex ripgrep would read: EXTENDED (`a|b`, `(x)`), and case-insensitive when
            # the pattern has no capital (rg --smart-case). Plain grep read `wineBin|Highball` as the
            # literal text with pipes in it and answered "0 hits" four times in one session about a
            # file that held all three words — on a Mac without ripgrep, every alternation (26/9).
            smart = [] if any(c.isupper() for c in args.pattern) else ["-i"]
            cmd = [grep, "-rnIE", *smart, *(f"--exclude-dir={d}" for d in _SEARCH_SKIP_DIRS),
                   "-e", args.pattern]
            if args.glob:
                cmd += [f"--include={args.glob}"]
            cmd += ["--", *targets]
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, cwd=self.cwd,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            async with asyncio.timeout(self.TIMEOUT_S):
                out_b, err_b = await proc.communicate()
        except asyncio.TimeoutError:
            _kill(proc)                       # it ran on after the answer, before this
            return {"ok": False, "error": "search timed out"}
        except asyncio.CancelledError:
            _kill(proc)                       # Stop, or a branch dropped: no orphaned ripgrep
            raise
        except Exception as exc:
            _kill(proc)
            return {"ok": False, "error": f"search failed: {type(exc).__name__}: {exc}"}
        lines = out_b.decode("utf-8", "replace").splitlines()
        # rg/grep: exit 0 = matches, 1 = no matches (not an error), >=2 = real error
        if proc.returncode not in (0, 1) and not lines:
            err = err_b.decode("utf-8", "replace")[:300] or "search error"
            # Name the pattern when the pattern is what broke. "parentheses not balanced" reads like
            # the project is broken; the model cannot act on it and did not.
            if any(m in err.lower() for m in ("parenthes", "unmatched", "regex", "repetition",
                                              "invalid", "bracket", "trailing backslash")):
                return {"ok": False, "error": (
                    f"the search pattern could not be compiled: {err.strip()} — escape regex "
                    f"metacharacters like ( ) [ ] {{ }} or search for a plain string instead.")}
            return {"ok": False, "error": err}
        matches = []
        for ln in lines[:n]:
            parts = ln.split(":", 2)
            if len(parts) == 3:
                f, lno, text = parts
                matches.append({"file": _shown(f) if _shown else f,
                                "line": int(lno) if lno.isdigit() else lno,
                                "text": text[:300]})
        return {"ok": True, "pattern": args.pattern, "matches": matches,
                "count": len(matches), "truncated": len(lines) > n}


class _BlueprintMixin:
    """Shared helper: resolve a BlueprintStore from session working_dir + fallback_dir."""

    async def _resolve_store(self):
        from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
        if self.db is None or not self.session_id:
            return None
        sess = await self.db.get_session(self.session_id)
        wd = (sess or {}).get("working_dir") or ""
        # Fix 6: if neither working_dir nor fallback_dir is set, return None to avoid
        # building BlueprintStore("") which would resolve to the process cwd.
        resolved = resolve_blueprint_base(wd, self.fallback_dir or "", self.session_id)
        if not resolved:
            return None
        return BlueprintStore(resolved)

    def _scope_store(self):
        """Return a BlueprintStore pinned to the STABLE global project dir (fallback_dir).

        Scope is project/session metadata recorded BEFORE working_dir is known (the architect
        scopes first, then `brief` sets working_dir).  Using _resolve_store() for scope would
        switch the base once working_dir is set, causing the gate in task_write/task_decompose
        to read an empty scope from <working_dir>/.glyph and falsely block planning.

        This resolver is intentionally synchronous and db-independent: scope lives in one
        fixed place regardless of what the session's working_dir becomes later.
        """
        from glyph.knowledge.blueprint import BlueprintStore
        if not self.fallback_dir:
            return None
        return BlueprintStore(self.fallback_dir)


class ScopeSetArgs(BaseModel):
    dimension: str = Field(..., description="One of: purpose, audience, features, content, technology, design, success_criteria, scope_boundaries.")
    value: str = Field(..., description="The answer for this scope dimension.")


class ScopeSetTool(_BlueprintMixin, Tool):
    name = "scope_set"
    description = "Record the user's answer for one project-scope dimension (required before planning)."
    args_model = ScopeSetArgs

    def __init__(self):
        self.db = None
        self.session_id = None
        self.fallback_dir = None
        self.emit = None  # optional: set by the engine to broadcast ScopeUpdated

    async def run(self, args: ScopeSetArgs) -> dict:
        from glyph.knowledge.scope import resolve_scope_dimension
        canonical = resolve_scope_dimension(args.dimension)
        if canonical is None:
            return {"ok": False, "error": (
                f"unknown dimension '{args.dimension}'. "
                "Valid: purpose, audience, features, content, technology, "
                "design, success_criteria, scope_boundaries"
            )}
        store = self._scope_store()
        if store is None:
            return {"ok": False, "error": "scope not available in this context"}
        store.set_scope(self.session_id, canonical, args.value)
        if self.emit is not None:
            from glyph.agent.events import ScopeUpdated
            self.emit(ScopeUpdated())
        return {"ok": True, **store.scope_status(self.session_id), "complete": store.scope_complete(self.session_id)}


class ScopeSkipArgs(BaseModel):
    dimension: str = Field(..., description="One of: purpose, audience, features, content, technology, design, success_criteria, scope_boundaries.")
    reason: str = Field(..., description="Why this dimension is not applicable.")


class ScopeSkipTool(_BlueprintMixin, Tool):
    name = "scope_skip"
    description = "Mark a project-scope dimension as not applicable (skipped) with a reason."
    args_model = ScopeSkipArgs

    def __init__(self):
        self.db = None
        self.session_id = None
        self.fallback_dir = None
        self.emit = None  # optional: set by the engine to broadcast ScopeUpdated

    async def run(self, args: ScopeSkipArgs) -> dict:
        from glyph.knowledge.scope import resolve_scope_dimension
        canonical = resolve_scope_dimension(args.dimension)
        if canonical is None:
            return {"ok": False, "error": (
                f"unknown dimension '{args.dimension}'. "
                "Valid: purpose, audience, features, content, technology, "
                "design, success_criteria, scope_boundaries"
            )}
        store = self._scope_store()
        if store is None:
            return {"ok": False, "error": "scope not available in this context"}
        store.set_scope(self.session_id, canonical, args.reason, skipped=True)
        if self.emit is not None:
            from glyph.agent.events import ScopeUpdated
            self.emit(ScopeUpdated())
        return {"ok": True, **store.scope_status(self.session_id), "complete": store.scope_complete(self.session_id)}


class ScopeStatusArgs(BaseModel):
    pass


class ScopeStatusTool(_BlueprintMixin, Tool):
    name = "scope_status"
    description = "Return the current project-scope: each covered dimension WITH its recorded value (and skipped flag), plus which dimensions are still missing. Use this to read back what has already been scoped."
    args_model = ScopeStatusArgs

    def __init__(self):
        self.db = None
        self.session_id = None
        self.fallback_dir = None

    async def run(self, args: ScopeStatusArgs) -> dict:
        store = self._scope_store()
        if store is None:
            return {"ok": False, "error": "scope not available in this context"}
        return {"ok": True, **store.scope_status(self.session_id), "complete": store.scope_complete(self.session_id)}


def _godot_checks_refusal(engine: str, checks: list[dict]) -> str:
    """'' when `checks` is fine; a refusal string when this is a Godot project (`engine ==
    "godot"`, wired from the run's already-computed detect_engine() result) and one of the
    `command`-typed checks shells out to the Godot binary directly. See
    glyph.agent.plan_guard.godot_shell_check_refusal for the shape it detects and why: such a
    check bypasses both the `godot` tool's narrowing/confinement and Fennara entirely."""
    if engine != "godot":
        return ""
    from glyph.agent.plan_guard import godot_shell_check_refusal
    for chk in checks or []:
        if not isinstance(chk, dict) or str(chk.get("type", "")).lower() != "command":
            continue
        cmd = chk.get("cmd") or chk.get("command") or ""
        refusal = godot_shell_check_refusal(cmd)
        if refusal:
            return refusal
    return ""


def _after_is_required(schema: dict, _cls) -> None:
    """`after` and `parent` are required in the schema the MODEL sees, so strict (grammar-
    constrained) tool calling always writes them — `[]` and `null` are both answers. In Python they
    stay optional: Glyph's own code, and a model without strict calling, may leave them out (then
    `after` is "not said", and a rewrite keeps the earlier one).

    `parent` joined `after` on 2026-11-07 (98947f0d): with only `after` required, GLM-5.3-Flash
    planned "1 parent + 6 leaves" and wrote four tasks `after: ["m1"]` with no `parent` at all —
    the milestone became a leaf the others waited for, promising the whole milestone on its own."""
    req = schema.setdefault("required", [])
    for name in ("after", "parent"):
        if name not in req:
            req.append(name)


class TaskWriteArgs(BaseModel):
    model_config = ConfigDict(json_schema_extra=_after_is_required)
    id: str = Field(..., description="Stable id (slug) for this task node.")
    title: str = Field(..., description="Short imperative title.")
    acceptance: str = Field("", description="How a reviewer verifies this task is done.")
    interfaces: str = Field("", description="What it consumes/produces vs sibling tasks.")
    parent: str | None = Field(None, description="Parent task id, or omit for a top-level task.")
    body: str = Field("", description="Full task detail / instructions for the executor.")
    checks: list[dict] = Field(default_factory=list, description="Machine-runnable acceptance checks: each {type: command|file_exists|file_contains|http_ok, ...}.")
    components: list[str] = Field(default_factory=list, description="Component id(s) this task works inside. Usually exactly one. List several ONLY for a genuinely cross-cutting change.")
    covers: list[str] = Field(
        default_factory=list,
        validation_alias=AliasChoices("covers", "cover"),
        description="Requirement or spec item ids (S1, R1, …) that this task delivers.",
    )

    @field_validator("parent", mode="before")
    @classmethod
    def _clean_parent(cls, v):
        if v is None:
            return None
        s = str(v).strip()
        if not s or s.casefold() in ("null", "none", "nil", "undefined"):
            return None
        return s
    reference: str = Field("", description="For a task that improves toward a quality goal: the reference file in the project and how to compare against it.")
    makes_reference: bool = Field(False, description="True for a task that creates the reference a quality goal is judged against.")
    part: str = Field("", description=("The repository this task works in: the name of one of the project's "
                                       "parts. Leave empty when the project has one repository, or when the "
                                       "task spans several — Glyph then reads it off the task's own checks."))
    after: list[str] | None = Field(None, description=(
        "The ids of the tasks whose result this one needs before it can start; [] if it needs "
        "none. Glyph runs several tasks at the same time, each in its own copy of the project — "
        "only list a task this one really needs: an extra wait makes the plan slower, a missing "
        "one costs a retry. A container's `after` applies to every task inside it. null = not "
        "said: it waits for the task before it."))


class TaskWriteTool(_BlueprintMixin, Tool):
    name = "task_write"
    description = ("Plan work you are about to carry out yourself: create or replace a task node in "
                   "the durable task tree Glyph executes, not a list of findings or to-dos for later. "
                   "The ONE way to plan. One "
                   "small, independently checkable task per unit of work, ids zero-padded in the order "
                   "they run, each with its `acceptance` and machine `checks` where a command can "
                   "decide it, and its `after`: the tasks it needs finished first ([] if none) — "
                   "Glyph runs several tasks at the same time. Do not start the work in the run that "
                   "writes the plan: say how many tasks it has. An existing tree is the person's — "
                   "change it when they agree.")
    args_model = TaskWriteArgs

    def __init__(self):
        self.db = None
        self.session_id = None
        self.fallback_dir = None
        self.emit = None  # optional: set by the engine to broadcast BlueprintUpdated
        # '' = unknown/non-Godot → the shell-check guard below never fires. Wired by the engine
        # (glyph.agent.engine._run's `_wire_blueprint`) from the SAME detect_engine() result that
        # already gates the `godot`/skill tools for this run — no separate detection invented.
        self.engine = ""
        self.parallel = 0   # the execution server's slots; wired by the engine
        # (current node | None) -> refusal | "": asked at the instant of the write, with nothing
        # awaited in between. Set per call by the coordinator's tools (agent/coordinator_tools.py):
        # a task that was todo when they read it may be running by the time the write lands.
        self.guard = None

    async def _project_parts(self) -> dict[str, str] | None:
        """The project's registered parts, name → root. {} when it has none; None when they could
        not be read — the address is then taken as given, since refusing a task over an unreadable
        project layer would stop the planner for nothing."""
        if self.db is None or not self.session_id:
            return None
        try:
            sess = await self.db.get_session(self.session_id)
            pid = (sess or {}).get("project_id") or ""
            rows = await self.db.list_parts(pid) if pid else []
        except Exception:
            return None
        return {str(r.get("name") or ""): str(r.get("root_dir") or "")
                for r in rows if r.get("name")}

    async def _working_dir(self) -> str:
        """The session's working folder — where explicit checks run, so what a relative path in them
        means. "" when unknown: a relative path then says nothing about the task's repository."""
        if self.db is None or not self.session_id:
            return ""
        try:
            sess = await self.db.get_session(self.session_id)
        except Exception:
            return ""
        return str((sess or {}).get("working_dir") or "")

    async def run(self, args: TaskWriteArgs) -> dict:
        store = await self._resolve_store()
        if store is None:
            return {"ok": False, "error": "task tree not available in this context"}
        # Scope lives in the stable global base (fallback_dir), not the working-dir-aware store.
        scope_store = self._scope_store()
        if scope_store is None:
            return {"ok": False, "error": "task tree not available in this context"}
        # The scope gate applies ONLY to project-build (scope-first) runs: don't write the tree while
        # scoping is half-done. A general plan (plan-task, or any task that never scoped) has no scope,
        # so allow when scope was never STARTED, or when it is fully complete. Block only started-but-incomplete.
        _st = scope_store.scope_status(self.session_id)
        if _st["covered"] and _st["missing"]:
            missing = ", ".join(m["key"] for m in _st["missing"])
            return {"ok": False, "error": f"Scope incomplete: {missing}. Use scope_set/scope_skip first."}
        _refusal = _godot_checks_refusal(self.engine, args.checks)
        if _refusal:
            return {"ok": False, "error": _refusal}
        # A task's repository. Checked against the project's registered parts by name: a misspelt
        # part would address the task to no repository and nobody would see why.
        _parts = await self._project_parts()
        _asked_part = (args.part or "").strip()
        if _asked_part and _parts is not None and _asked_part not in _parts:
            _known = (", ".join(sorted(_parts)) if _parts
                      else "none — this project has no registered parts, so leave `part` empty")
            return {"ok": False, "error": (f"unknown part '{_asked_part}'; the project's parts are: "
                                           f"{_known}")}
        from glyph.knowledge.blueprint import TaskNode
        from glyph.knowledge.requirements import LedgerStore
        _ls = LedgerStore(self.fallback_dir) if self.fallback_dir else None
        if _ls is not None and _ls.exists(self.session_id) and args.covers:
            _known = {r.id for r in _ls.load(self.session_id).requirements if r.status == "active"}
            _bad = [c for c in args.covers if c not in _known]
            if _bad:
                return {"ok": False, "error": (f"unknown requirement id(s) {_bad}; the active ids are "
                                               f"{sorted(_known, key=lambda x: int(x[1:]))}")}
        # Rewriting a task that already exists keeps what its earlier attempts left on record about
        # OWNERSHIP — dropped, a replanned task counted as brand new, and the gate its first attempt
        # committed read as independent evidence for it — and the tasks UNDER it: dropped from the
        # file, a rewritten milestone was read with no children, counted as settled, and its new
        # promise was never judged. The plan itself — title, acceptance, checks, status — is the
        # planner's to replace; a rewritten fix task with a promise of its own is judged as its own.
        try:
            prior = store.get_node(self.session_id, args.id) if args.id else None
        except Exception:
            prior = None
        if prior is not None and prior.status == "done":
            return {"ok": False, "error": (f"task '{args.id}' is done — finished work is not "
                                           "rewritten. Add a new task (a new id) for what is left.")}
        if prior is not None and prior.status == "cancelled":
            return {"ok": False, "error": (f"task '{args.id}' is cancelled — a settled task is not "
                                           "rewritten. Add a new task (a new id) for what is wanted.")}
        kept = {}
        if prior is not None:
            same_promise = ((args.acceptance or "") == (prior.acceptance or "")
                            and list(args.checks or []) == list(prior.checks or []))
            kept = {"delegation_id": prior.delegation_id, "baseline": dict(prior.baseline or {}),
                    # The repository this task is addressed to is the task's ADDRESS, not its
                    # promise: a planner rewriting the promise is not moving the work to another
                    # repository. Dropped here, the address would be erased on every rewrite, and
                    # the symptom would surface somewhere else entirely.
                    "part": prior.part,
                    # What it waits for is part of the plan's SHAPE, not its promise: a rewrite that
                    # does not mention it keeps it (`after` absent from the call), as with `part`.
                    "after": (list(prior.after) if prior.after is not None else None),
                    "touched": list(prior.touched or []), "fix_rounds": prior.fix_rounds,
                    "fix_for": prior.fix_for if same_promise else "", "unjudged": prior.unjudged,
                    "settled_at": prior.settled_at, "children": list(prior.children or []),
                    "handed_over": prior.handed_over,
                    # What the coordinator recorded on it (agent/coordinator_tools.py): where the
                    # task came from stands; its instruction for the next attempt stands only while
                    # the promise it was written against does.
                    "added_by": prior.added_by,
                    "retry_note": prior.retry_note if same_promise else "",
                    "retry_failed": prior.retry_failed if same_promise else ""}
            if same_promise and prior.children:
                # The same promise: its record stands. Rebuilt from scratch, a milestone's NO was
                # dropped and a finished plan read Done over a promise that did not hold.
                kept["check_results"] = list(prior.check_results or [])
            if not same_promise and prior.children:
                # A milestone with a new promise: nobody has judged it (left unmarked, a finished plan
                # read Done over it, with no Run plan on offer), and the rounds spent on the old promise
                # are not this one's — handed over after zero attempts otherwise.
                kept["fix_rounds"], kept["handed_over"] = 0, ""
                if (args.acceptance or "").strip() or list(args.checks or []):
                    kept["unjudged"] = "its promise was rewritten and has not been judged"
        # Writing a NEW task under a parent DEMOTES that parent from leaf to container, and only
        # leaves cover a requirement — so a planner following the tree instruction's "decompose
        # every phase and task with `parent`" uncovered whatever the parent covered, and the next
        # run's gate refused the plan naming a requirement whose task was being worked on. Same
        # rule, and the same helper, as the other door (BlueprintStore.decompose).
        #
        # NEW is the whole of it. Inheritance preserves a promise when a leaf GAINS children; it
        # has nothing to say about a task the planner is REWRITING, and applied there it silently
        # reassigned requirements: a child covering R2, rewritten with covers=[], came back
        # covering the PARENT's R1 — neither empty nor what it covered before, so a planner could
        # not say "this no longer covers anything" and the ledger recorded a delivery nobody
        # connected. A rewrite uses its arguments exactly as given: empty means empty. The decision
        # is here rather than in the helper because it is about this call's LIFECYCLE, not about
        # the rule — `decompose` only ever creates new children and has no notion of a prior.
        from types import SimpleNamespace
        from glyph.knowledge.blueprint import inherited_promise
        _parent_node = None
        if args.parent and prior is None:
            try:
                _parent_node = store.get_node(self.session_id, args.parent)
            except Exception:
                _parent_node = None
        _asked = SimpleNamespace(covers=list(args.covers), reference=args.reference,
                                 makes_reference=args.makes_reference)
        _promise = (vars(_asked) if _parent_node is None
                    else inherited_promise(_asked, _parent_node))
        # The address: the one asked for, else read off the task's own (new) checks
        # (`cd /…/api && …`), else the one a rewrite keeps — the planner is never made to keep it up.
        # The checks come before the prior address: a rewrite that moved them to another repository
        # has moved the work, and the old address would name the wrong repository.
        _prior_part = kept.pop("part", "") or ""
        _node = TaskNode(
            id=args.id, title=args.title, acceptance=args.acceptance,
            interfaces=args.interfaces, parent=args.parent, body=args.body,
            checks=args.checks, components=list(args.components),
            part="", **_promise, **kept)
        if _parts is None:
            # The parts could not be read: the address is taken as given (see _project_parts).
            _node.part = _asked_part or _prior_part
        elif len(_parts) >= 2:
            # Only a project of several repositories addresses tasks (the same guard as the engine's
            # plan-start backfill). On one repository an address pairs nothing, and it split the
            # tree: the (since removed) component waves refused to pair a task whose checks named
            # the part and one whose did not (final review, 2026-09-26). The field's description
            # already says to leave it empty there, so an explicit one is dropped without a word.
            from glyph.agent.task_part import derive_part
            _node.part = (_asked_part
                          or derive_part(_node, _parts, base=await self._working_dir())
                          or _prior_part)
        if self.guard is not None:
            _why = self.guard(store.get_node(self.session_id, args.id))
            if _why:
                return {"ok": False, "error": _why}
        if "after" in args.model_fields_set:
            _node.after = (list(dict.fromkeys(a for a in args.after if a))
                           if args.after is not None else None)
        from glyph.agent import plan_ready as _plan_ready
        try:
            _all = store.list_nodes(self.session_id)
        except Exception:
            _all = []
        _problem = _plan_ready.after_problem([n for n in _all if n.id != _node.id], _node)
        if _problem:
            return {"ok": False, "error": _problem}
        try:
            store.write_node(self.session_id, _node)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if prior is not None and ((args.acceptance or "") != (prior.acceptance or "")
                                  or list(args.checks or []) != list(prior.checks or [])):
            # A milestone's promise rewritten while a round to make it hold is still to run: that
            # fix task carries the old promise and checks, and judged on them it would block, and the
            # new promise would never be judged. It serves the milestone, so it takes the new one.
            for cid in list(prior.children or []):
                try:
                    child = store.get_node(self.session_id, cid)
                    if child is None or child.fix_for != args.id or child.status == "done":
                        continue
                    changed = False
                    if (child.acceptance or "") == (prior.acceptance or ""):
                        child.acceptance, changed = args.acceptance or "", True
                    if list(child.checks or []) == list(prior.checks or []):
                        child.checks, changed = list(args.checks or []), True
                    if changed:
                        store.write_node(self.session_id, child)
                except Exception:
                    pass
        if self.emit is not None:
            from glyph.agent.events import BlueprintUpdated
            self.emit(BlueprintUpdated())
        try:
            _starts = _plan_ready.describe_wait(_node, store.list_nodes(self.session_id),
                                                int(self.parallel or 0))
        except Exception:
            _starts = ""
        return {"ok": True, "id": args.id, **({"part": _node.part} if _node.part else {}),
                **({"starts": _starts} if _starts else {})}


class _ComponentMixin:
    """Shared helper: resolve a ComponentStore from the session's working_dir. Unlike scope (which
    is recorded before a working dir exists), the boundary manifest lives IN the repo, so it is only
    available once the session has one."""

    async def _components(self):
        from glyph.knowledge.components import ComponentStore
        if self.db is None or not self.session_id:
            return None
        sess = await self.db.get_session(self.session_id)
        wd = (sess or {}).get("working_dir") or ""
        return ComponentStore(wd) if wd else None


class ComponentStatusArgs(BaseModel):
    pass


class ComponentStatusTool(_ComponentMixin, Tool):
    name = "component_status"
    description = ("List the project's components (the flat set of parts it is built from) and "
                   "whether the boundaries have been drawn yet.")
    args_model = ComponentStatusArgs

    def __init__(self):
        self.db = None
        self.session_id = None

    async def run(self, args: ComponentStatusArgs) -> dict:
        from glyph.knowledge.components import validate
        store = await self._components()
        if store is None:
            return {"ok": False, "error": "no working directory yet — call brief first"}
        comps = store.load()
        return {"ok": True, "complete": bool(comps),
                "components": [{"id": c.id, "name": c.name, "purpose": c.purpose,
                                "paths": c.paths, "depends_on": c.depends_on, "kind": c.kind}
                               for c in comps],
                "count": len(comps),
                "validation": validate(comps)}


class ComponentWriteArgs(BaseModel):
    id: str = Field("", description="Stable slug id. Omit to derive it from the name.")
    name: str = Field(..., description="Short name, e.g. 'Dungeon builder'.")
    purpose: str = Field("", description="ONE sentence: the single thing this component is for.")
    paths: list[str] = Field(default_factory=list, description="Repo-relative directories this component owns, e.g. ['src/dungeon'].")
    depends_on: list[str] = Field(default_factory=list, description="Ids of the components this one may use. Shared code needs no declaration.")
    generated: list[str] = Field(default_factory=list, description="Globs of generated/vendored output inside those paths.")
    kind: str = Field("normal", description="'normal', or 'kernel' for the one shared component everything may read.")


class ComponentWriteTool(_ComponentMixin, Tool):
    name = "component_write"
    description = ("Create or replace one component boundary: what it is for, which paths it owns, "
                   "and which other components it may use. Components are a FLAT list — there are "
                   "no sub-components.")
    args_model = ComponentWriteArgs

    def __init__(self):
        self.db = None
        self.session_id = None

    async def run(self, args: ComponentWriteArgs) -> dict:
        from glyph.knowledge.components import make_component, validate
        store = await self._components()
        if store is None:
            return {"ok": False, "error": "no working directory yet — call brief first"}
        comp = make_component(args.name, id=args.id or None, purpose=args.purpose,
                              paths=list(args.paths), depends_on=list(args.depends_on),
                              generated=list(args.generated), kind=args.kind or "normal",
                              source="declared")
        proposed = [c for c in store.load() if c.id != comp.id] + [comp]
        report = validate(proposed)
        if report["errors"]:
            # errors block the write: an ambiguous or over-cap map makes enforcement nondeterministic
            return {"ok": False, "error": "; ".join(report["errors"])}
        store.save(proposed)
        return {"ok": True, "id": comp.id, "components": [c.id for c in proposed],
                "warnings": report["warnings"]}


class TaskNextArgs(BaseModel):
    pass


class TaskNextTool(_BlueprintMixin, Tool):
    name = "task_next"
    description = ("Return the next actionable leaf task (id, title, acceptance, interfaces, body) "
                   "to execute, or null when the tree is complete.")
    args_model = TaskNextArgs

    def __init__(self):
        self.db = None
        self.session_id = None
        self.fallback_dir = None

    async def run(self, args: TaskNextArgs) -> dict:
        store = await self._resolve_store()
        if store is None:
            return {"ok": False, "error": "task tree not available in this context"}
        n = store.next_leaf(self.session_id)
        task = None if n is None else {"id": n.id, "title": n.title, "acceptance": n.acceptance,
                                       "interfaces": n.interfaces, "body": n.body,
                                       "components": list(n.components)}
        return {"ok": True, "task": task, "complete": store.is_complete(self.session_id)}


class TaskStatusArgs(BaseModel):
    id: str = Field(..., description="Task id.")
    status: str = Field(..., description="todo | in_progress | done | blocked")


#: What the conversation agent is told when it starts a task of the plan itself.
PLAN_HANDOVER = ("Glyph runs the plan itself: each task goes to a sub-agent of its own, the task's "
                 "own checks decide when it is done, and Glyph reads each result and reports as it "
                 "goes. It starts when this reply ends — do not do the task here. End your turn with "
                 "one short line.")


class TaskStatusTool(_BlueprintMixin, Tool):
    name = "task_status"
    description = "Update a task's status (todo/in_progress/done/blocked)."
    args_model = TaskStatusArgs

    def __init__(self):
        self.db = None
        self.session_id = None
        self.fallback_dir = None
        self.emit = None  # optional: set by the engine to broadcast BlueprintUpdated
        # () -> None, set by the engine on a conversation run: asks for the plan to run as a plan.
        # A conversation agent that set a task in_progress went on to do it in its own thread — 38
        # commands, no sub-agent, and the task's checks never ran before it marked it done (26/9).
        self.hand_over = None

    async def run(self, args: TaskStatusArgs) -> dict:
        store = await self._resolve_store()
        if store is None:
            return {"ok": False, "error": "task tree not available in this context"}
        if args.status == "cancelled":
            return {"ok": False, "error": ("a task is cancelled with a reason, not by a status change here — "
                                           "todo | in_progress | done | blocked")}
        if args.status == "in_progress" and self.hand_over is not None:
            node = store.get_node(self.session_id, args.id)
            if node is not None and not node.children and node.status == "todo":
                self.hand_over()
                return {"ok": False, "handed_over": True, "error": PLAN_HANDOVER}
        if args.status == "done" and getattr(self, "planning_only", False):
            return {"ok": False, "error": "Do not mark tasks done while planning — Glyph executes and verifies each task when the plan runs."}
        changed = store.set_status(self.session_id, args.id, args.status)
        if not changed:
            return {"ok": False, "error": "no such task or invalid status"}
        if args.status == "done":
            # A milestone this rolled up to done was judged by nobody: marked, so the Plan tab says
            # so and offers Run plan, instead of Done over a promise nobody looked at.
            from glyph.agent.milestones import ancestors, mark_owed
            mark_owed(lambda: store.list_nodes(self.session_id), lambda i: store.get_node(self.session_id, i),
                      lambda n: store.write_node(self.session_id, n),
                      "a task under it was marked done in the conversation, and it has not been "
                      "judged since",
                      force=[*changed, *ancestors(args.id, lambda i: store.get_node(self.session_id, i))])
        if self.emit is not None:
            from glyph.agent.events import BlueprintUpdated
            self.emit(BlueprintUpdated())
        return {"ok": True, "id": args.id, "status": args.status}


def _ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


class TaskDecomposeArgs(BaseModel):
    parent: str = Field(..., description="Parent task id to split into subtasks.")
    children: list[dict] = Field(..., description="Subtasks: each {id, title, acceptance?, interfaces?, body?}.")


class TaskDecomposeTool(_BlueprintMixin, Tool):
    name = "task_decompose"
    description = ("Split a too-big or unclear task into smaller subtasks under it. Use when a task "
                   "won't fit a single focused execution.")
    args_model = TaskDecomposeArgs

    def __init__(self):
        self.db = None
        self.session_id = None
        self.fallback_dir = None
        self.emit = None  # optional: set by the engine to broadcast BlueprintUpdated
        # See TaskWriteTool.engine — same wiring, same reason: this tool writes `checks` too
        # (one set per child), so it needs the same guard against a raw Godot shell invocation.
        self.engine = ""
        self.guard = None  # see TaskWriteTool.guard

    async def run(self, args: TaskDecomposeArgs) -> dict:
        store = await self._resolve_store()
        if store is None:
            return {"ok": False, "error": "task tree not available in this context"}
        # Scope lives in the stable global base (fallback_dir), not the working-dir-aware store.
        scope_store = self._scope_store()
        if scope_store is None:
            return {"ok": False, "error": "task tree not available in this context"}
        # The scope gate applies ONLY to project-build (scope-first) runs: don't write the tree while
        # scoping is half-done. A general plan (plan-task, or any task that never scoped) has no scope,
        # so allow when scope was never STARTED, or when it is fully complete. Block only started-but-incomplete.
        _st = scope_store.scope_status(self.session_id)
        if _st["covered"] and _st["missing"]:
            missing = ", ".join(m["key"] for m in _st["missing"])
            return {"ok": False, "error": f"Scope incomplete: {missing}. Use scope_set/scope_skip first."}
        from glyph.knowledge.blueprint import TaskNode
        kids = []
        # Splitting a task does not move it: a child works in the repository its parent was
        # addressed to, unless the split says otherwise. Read before the loop so every child gets
        # the same answer.
        _parent = store.get_node(self.session_id, args.parent)
        _parent_part = getattr(_parent, "part", "") or ""
        for c in args.children:
            # The id is made usable by the store ("Step 2." becomes "step-2") and namespaced when it
            # is already taken, and the answer below says what it became. Refusing the whole batch
            # over one id a model wrote its own way threw away the pieces that were fine.
            cid = c.get("id", "")
            if not str(c.get("title") or "").strip() and not cid:
                return {"ok": False, "error": "every child needs a title (and preferably an id)"}
            _refusal = _godot_checks_refusal(self.engine, c.get("checks", []))
            if _refusal:
                return {"ok": False, "error": _refusal}
            kids.append(TaskNode(id=cid, title=c.get("title") or cid, acceptance=c.get("acceptance", ""),
                                 interfaces=c.get("interfaces", ""), body=c.get("body", ""),
                                 checks=c.get("checks", []),
                                 part=str(c.get("part") or "") or _parent_part))
        if _parent is None:
            return {"ok": False, "error": f"no such task: {args.parent}"}
        if _parent.status == "cancelled":
            # As task_write refuses it: settled with a reason, and work split under it would run
            # under a task that says it is not wanted.
            return {"ok": False, "error": (f"task '{args.parent}' is cancelled — a settled task is not "
                                           "split. Add a new task (a new id) for what is wanted.")}
        if not kids:
            return {"ok": False, "error": "give at least one child task to split it into"}
        if self.guard is not None:
            _why = self.guard(store.get_node(self.session_id, args.parent))
            if _why:
                return {"ok": False, "error": _why}
        try:
            added = store.decompose(self.session_id, args.parent, kids)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if not added:
            return {"ok": False, "error": f"no such task: {args.parent}"}
        if self.emit is not None:
            from glyph.agent.events import BlueprintUpdated
            self.emit(BlueprintUpdated())
        out = {"ok": True, "parent": args.parent, "added": added,
               "tasks": [{"asked": c.id, "id": nid, "title": c.title, "n": i + 1}
                         for i, (c, nid) in enumerate(zip(kids, added))]}
        # One entry per child, in order, never keyed by the id that was asked for: two children can
        # ask for the same id, and a map then said "step-1 → a-step-1" about the one that DID get
        # "step-1" — the model marked its sibling's task done on the strength of it.
        renamed = [t for t in out["tasks"] if t["asked"] != t["id"]]
        if renamed:
            # Say it plainly, or the next call addresses a task that belongs to someone else. Named
            # by what tells the children apart: the title when it is one, and otherwise the place in
            # the list — a child with no title of its own is titled after the id it asked for, which
            # is the very thing two children can share.
            def _which(t):
                title = (t["title"] or "").strip()
                label = (f"'{title}'" if title and title != t["asked"]
                         else f"the {_ordinal(t['n'])} child you listed")
                return label + f" is {t['id']}" + (f" (you asked for {t['asked']})" if t["asked"] else "")
            out["renamed"] = renamed
            out["note"] = ("These tasks were written under a different id — use it: "
                           + ", ".join(_which(t) for t in renamed))
        return out
