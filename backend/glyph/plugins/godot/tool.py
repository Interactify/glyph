"""Godot tool — drive the Godot engine for game/3D projects.

Discrete actions give the small model the deterministic feedback loop a game build needs:

  check  — parse the project's GDScript for errors WITHOUT running it (fast correctness signal)
  run    — run the project/scene headless for N frames, capturing print() output + runtime errors
  script — run an ad-hoc GDScript (SceneTree) headless and capture its output
  export — build the game via an export preset
  info   — read project.godot (name, main scene) + list scenes/scripts (no Godot launch)
  render — render a scene to a PNG with the REAL renderer and return it as a base64 screenshot
           so the model can SEE the result (it flows through the same vision pipeline as browser
           screenshots). NOTE: real rendering briefly opens a Godot window — it cannot run under the
           headless dummy renderer, which produces no frames.

All file paths are confined to the session working dir (`self.cwd`); every launch is
timeout-bounded so a hung Godot can never wedge the run.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import sys
import uuid
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field

from glyph.procgroup import group_pgid, reap_group
from glyph.tools.base import Tool

# The capture harness: a custom MainLoop that loads an arbitrary scene, lets it render a few
# frames, then saves the root viewport to PNG. In Godot's MainLoop, _process returns true to QUIT
# and false to CONTINUE (validated against Godot 4.7).
_RENDER_HARNESS = """extends SceneTree
var _f := 0
func _initialize():
\tvar ps = load({scene})
\tif ps == null or not (ps is PackedScene):
\t\tpush_error("glyph: cannot load the scene"); quit(1); return
\troot.add_child(ps.instantiate())
func _process(_d):
\t_f += 1
\tif _f < {wait}:
\t\treturn false
\tvar img = root.get_texture().get_image()
\tvar err = img.save_png({out})
\tif err != OK:
\t\tpush_error("glyph: save_png failed err=" + str(err))
\tquit()
\treturn true
"""

_ERR_MARKERS = ("SCRIPT ERROR", "Parse Error", "ERROR:", "Cannot ", "Failed to")


def default_binary() -> str | None:
    """Locate the Godot binary: GLYPH_GODOT env → the macOS app bundle → PATH."""
    env = os.environ.get("GLYPH_GODOT")
    if env and Path(env).exists():
        return env
    mac = "/Applications/Godot.app/Contents/MacOS/Godot"
    if Path(mac).exists():
        return mac
    for name in ("godot4", "godot"):
        found = shutil.which(name)
        if found:
            return found
    return None


def fennara_cli() -> str | None:
    """Locate the `fennara` CLI (distinct from the `fennara-mcp` server binary that
    `glyph.plugins.godot.provision.fennara_launcher` finds): GLYPH_FENNARA_CLI env → the platform
    install path → PATH. Mirrors `default_binary`'s and `fennara_launcher`'s lookup order —
    same shape, different binary name.

    Used only by `GodotTool._export` to run `fennara prepare-export` before a real export, so
    a build made through Glyph doesn't ship the Fennara development addon inside it. Kept here
    (not in `glyph.plugins.godot.provision`) because it is this file's own concern: nothing about
    exporting a build touches MCP server provisioning.
    """
    env = os.environ.get("GLYPH_FENNARA_CLI")
    if env and Path(env).exists():
        return env
    if sys.platform == "darwin":
        mac = Path.home() / "Library" / "Application Support" / "Fennara" / "bin" / "fennara"
        if mac.exists():
            return str(mac)
    elif sys.platform == "win32":
        win = Path(os.environ.get("LOCALAPPDATA", "")) / "Fennara" / "bin" / "fennara.exe"
        if win.exists():
            return str(win)
    else:
        lin = Path.home() / ".local" / "share" / "fennara" / "bin" / "fennara"
        if lin.exists():
            return str(lin)
    return shutil.which("fennara")


class GodotArgs(BaseModel):
    action: Literal["check", "run", "script", "export", "info", "render", "open_editor"] = Field(
        ..., description="Which Godot action to perform.")
    path: Optional[str] = Field(
        default=None,
        description=("Project directory (default: the Godot project in the working dir — the working "
                     "dir itself, or its one subfolder with a project.godot). For 'script' it may be "
                     "a .gd file to run."))
    code: Optional[str] = Field(
        default=None, description="Inline GDScript to run for the 'script' action (a SceneTree script).")
    scene: Optional[str] = Field(
        default=None,
        description="Scene to run/render (e.g. 'res://main.tscn' or a path within the project). "
                    "Defaults to the project's main scene for 'run'.")
    frames: int = Field(
        default=5, description="How many frames to run before quitting (run), or to wait before capturing (render).")
    preset: Optional[str] = Field(default=None, description="Export preset name (export), from export_presets.cfg.")
    output: Optional[str] = Field(default=None, description="Output path for 'export' (within the project).")
    timeout_sec: int = Field(default=180, description="Max seconds before the Godot process is killed.")


class GodotTool(Tool):
    name = "godot"
    description = (
        "Drive the Godot game engine from the command line. Actions: check (parse the project's GDScript "
        "for errors WITHOUT running it — fast correctness check), run (run the project/scene headless for "
        "N frames, returns print() output + any runtime errors — a smoke test), script (run an ad-hoc "
        "GDScript and capture its output), export (build the game via an export preset), info (read "
        "project.godot + list scenes/scripts), render (render a scene to an image so you can SEE it — use "
        "this to visually verify a scene). Use check/run constantly as your build loop, and render to "
        "confirm how it looks. open_editor opens the Godot EDITOR on this project the way Glyph's dev "
        "environment does and waits until Fennara has connected — the only right way to open it; "
        "never launch Godot through the shell. When using Fennara as the backend, only export and "
        "open_editor are available (the others are handled by Fennara's MCP tools instead, and the "
        "tool will name which one replaces the one you requested). Paths are relative to the Godot "
        "project folder."
    )
    args_model = GodotArgs

    # None = every action. A set narrows it: with Fennara as the backend only `export` remains,
    # because that is the one thing Fennara cannot do.
    allowed_actions: set[str] | None = None

    _FENNARA_REPLACEMENT = {
        "check": "script_diagnostics", "run": "runtime_session", "script": "runtime_script",
        "info": "get_scene_tree", "render": "screenshot_scene",
    }

    def __init__(self, binary: str | None = None):
        self.cwd = "."          # set per-run to the session working dir
        self.binary = binary    # optional override; falls back to auto-detection
        # async (godot_folder) -> dict, wired per project by the server: opens the editor through the
        # dev environment (the same supervised process the Dev-env tab starts) and waits for Fennara.
        self.editor_opener = None

    # ---- helpers ----------------------------------------------------------
    def _resolve_binary(self) -> str | None:
        return self.binary or default_binary()

    def _project(self, path: str | None) -> str:
        """Resolve a project dir confined to cwd. Raises ValueError if it escapes the working dir.

        A folder without a project.godot resolves to the Godot project one level down when there is
        exactly one (`project_dirs`) — a project folder holding `game/` beside `docs/` answered
        `info` with "no project.godot" and ran `--path` on a folder Godot does not recognise. Two or
        more is a question for the caller, not a guess."""
        from glyph.project_dirs import godot_project_dirs
        if path and path.endswith(".gd"):
            return str(self._script_in_project(path)[0])
        base = Path(self.cwd).resolve()
        target = (base / path).resolve() if path else base
        if base != target and base not in target.parents:
            raise ValueError(f"path '{path}' is outside the working directory")
        if target.is_file() and target.name == "project.godot":
            target = target.parent            # the project file names its project
        if target.is_dir() and not (target / "project.godot").is_file():
            found = godot_project_dirs(str(target))
            if len(found) == 1:
                return str(Path(found[0][1]).resolve())
            if len(found) > 1:
                names = ", ".join(f"{os.path.relpath(p, base)}/" for _, p in found)
                raise ValueError(f"this folder holds more than one Godot project ({names}) — pass "
                                 f"`path` to say which")
        return str(target)

    def _script_in_project(self, path: str) -> tuple[Path, Path]:
        """(project folder, script) for one .gd file, named from the working dir or — as the tool's
        description says — from the Godot project's folder, with or without `res://`."""
        base = Path(self.cwd).resolve()
        script = (base / path).resolve()
        if path.startswith("res://") or (base in script.parents and not script.is_file()):
            script = (Path(self._project(None)) / path.removeprefix("res://")).resolve()
        if base not in script.parents:
            raise ValueError(f"path '{path}' is outside the working directory")
        if not script.is_file():
            raise ValueError(f"no script at '{path}'")
        for folder in script.parents:
            if (folder / "project.godot").is_file():
                return folder, script
            if folder == base:
                break
        raise ValueError(f"'{path}' is not in a Godot project (no project.godot above it)")

    def _scene_res(self, project: str, scene: str) -> str:
        """Normalise a scene reference to a res:// path."""
        if scene.startswith("res://"):
            return scene
        p = Path(scene)
        abs_p = p if p.is_absolute() else Path(project) / p
        if not p.is_absolute() and not abs_p.exists() and (Path(self.cwd) / p).exists():
            # Given relative to the working dir (`game/scenes/main.tscn`), as files and shell teach —
            # not to a Godot project one folder down.
            abs_p = Path(self.cwd) / p
        try:
            rel = abs_p.resolve().relative_to(Path(project).resolve())
        except ValueError:
            return scene  # leave as-is; Godot will report if it can't find it
        return "res://" + str(rel)

    async def _launch(self, cmd: list[str], timeout: int, env: dict | None = None) -> tuple[int | None, str, str, bool]:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env={**os.environ, **(env or {})}, start_new_session=True)
        pgid = group_pgid(proc)           # right after spawn; see procgroup.group_pgid for why
        timed_out = False
        try:
            async with asyncio.timeout(timeout):
                out_b, err_b = await proc.communicate()
        except asyncio.TimeoutError:
            timed_out = True
            reap_group(pgid)
            await proc.wait()
            out_b, err_b = b"", b""
        finally:
            # Every exit path, not just the timeout. A Godot run that finishes normally can still
            # have spawned something that outlives it — an exported game, a `--script` that
            # launched a server — and reaping only from the timeout branch left those running.
            reap_group(pgid)
        return (proc.returncode, out_b.decode(errors="replace"), err_b.decode(errors="replace"), timed_out)

    @staticmethod
    def _errors(text: str) -> list[str]:
        return [ln.strip() for ln in text.splitlines() if any(m in ln for m in _ERR_MARKERS)]

    # ---- actions ----------------------------------------------------------
    async def run(self, args: GodotArgs) -> dict:
        if args.action == "open_editor":
            return await self._open_editor(args)
        if self.allowed_actions is not None and args.action not in self.allowed_actions:
            better = self._FENNARA_REPLACEMENT.get(args.action)
            return {"ok": False,
                    "error": (f"This project is driven through Fennara, so `godot {args.action}` "
                              f"is off. Use the Fennara tool `{better}` instead."
                              if better else
                              f"`godot {args.action}` is off for this project.")}
        binary = self._resolve_binary()
        if not binary:
            return {"ok": False, "error": "Godot binary not found. Install Godot or set the GLYPH_GODOT "
                    "environment variable / godot_path setting to its path."}
        try:
            project = self._project(args.path if args.action != "script" or not (args.path or "").endswith(".gd") else None)
        except ValueError as e:
            return {"ok": False, "error": str(e)}

        if args.action == "info":
            return self._info(project)
        if args.action == "check":
            return await self._check(binary, project, args)
        if args.action == "run":
            return await self._run_scene(binary, project, args)
        if args.action == "script":
            return await self._script(binary, project, args)
        if args.action == "export":
            return await self._export(binary, project, args)
        if args.action == "render":
            return await self._render(binary, project, args)
        return {"ok": False, "error": f"unknown action {args.action!r}"}

    async def _open_editor(self, args: GodotArgs) -> dict:
        try:
            project = self._project(args.path)
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        if not (Path(project) / "project.godot").is_file():
            return {"ok": False, "error": ("there is no Godot project here to open (no project.godot "
                                           "in the working directory or one folder below it)")}
        if self.editor_opener is None:
            return {"ok": False, "error": ("Glyph cannot open the editor from this run. Ask the person "
                                           f"to open {project} in Godot (and press Set Up Fennara in "
                                           "its Fennara dock). Do not launch Godot through the shell.")}
        try:
            return await self.editor_opener(project)
        except Exception as exc:  # noqa: BLE001 — a failed open is reported, never raised
            return {"ok": False, "error": f"could not open the editor: {type(exc).__name__}: {exc}"}

    def _info(self, project: str) -> dict:
        cfg = Path(project) / "project.godot"
        if not cfg.exists():
            return {"ok": False, "error": f"no project.godot in {project}"}
        text = cfg.read_text(encoding="utf-8", errors="replace")
        name = (re.search(r'config/name\s*=\s*"([^"]*)"', text) or [None, None])[1]
        main = (re.search(r'run/main_scene\s*=\s*"([^"]*)"', text) or [None, None])[1]
        root = Path(project)
        scenes = sorted(str(p.relative_to(root)) for p in root.rglob("*.tscn"))
        scripts = sorted(str(p.relative_to(root)) for p in root.rglob("*.gd"))
        return {"ok": True, "name": name, "main_scene": main,
                "scenes": scenes[:200], "scripts": scripts[:200],
                "scene_count": len(scenes), "script_count": len(scripts)}

    async def _check(self, binary: str, project: str, args: GodotArgs) -> dict:
        # Parse-only check (no _ready side effects): --check-only over each .gd file.
        root = Path(project)
        if args.path and args.path.endswith(".gd"):
            files = [self._script_in_project(args.path)[1]]
        else:
            files = sorted(root.rglob("*.gd"))
        if not files:
            return {"ok": True, "checked": 0, "errors": [], "note": "no GDScript files found"}
        failures: list[dict] = []
        checked = 0
        for f in files[:100]:
            checked += 1
            rc, out, err, timed = await self._launch(
                [binary, "--headless", "--path", project, "--check-only", "--script", str(f)],
                timeout=min(args.timeout_sec, 60))
            errs = self._errors(out + "\n" + err)
            if timed or rc not in (0, None) or errs:
                failures.append({"file": str(f.relative_to(root)),
                                 "errors": errs or ([f"timed out"] if timed else [f"exit {rc}"])})
        return {"ok": not failures, "checked": checked, "failures": failures,
                "truncated": len(files) > 100}

    async def _run_scene(self, binary: str, project: str, args: GodotArgs) -> dict:
        cmd = [binary, "--headless", "--path", project]
        if args.scene:
            cmd.append(self._scene_res(project, args.scene))
        cmd += ["--quit-after", str(max(1, args.frames))]
        rc, out, err, timed = await self._launch(cmd, timeout=args.timeout_sec)
        errs = self._errors(out + "\n" + err)
        return {"ok": (not timed) and not errs, "timed_out": timed, "exit_code": rc,
                "output": out[-6000:], "errors": errs, "frames": args.frames}

    async def _script(self, binary: str, project: str, args: GodotArgs) -> dict:
        tmp_dir = Path(project) / ".glyph_tmp"
        cleanup = None
        try:
            if args.code:
                tmp_dir.mkdir(parents=True, exist_ok=True)
                script_path = tmp_dir / f"__glyph_{uuid.uuid4().hex}.gd"
                script_path.write_text(args.code, encoding="utf-8")
                cleanup = script_path
            elif args.path and args.path.endswith(".gd"):
                p = Path(args.path)
                script_path = p if p.is_absolute() else Path(project) / args.path
                if not p.is_absolute() and not script_path.exists() and (Path(self.cwd) / p).exists():
                    script_path = Path(self.cwd) / p   # given from the working dir, like scene paths
            else:
                return {"ok": False, "error": "script needs either 'code' or a 'path' to a .gd file"}
            rc, out, err, timed = await self._launch(
                [binary, "--headless", "--path", project, "--script", str(script_path)],
                timeout=args.timeout_sec)
            errs = self._errors(out + "\n" + err)
            return {"ok": (not timed) and rc in (0, None) and not errs, "timed_out": timed,
                    "exit_code": rc, "output": out[-6000:], "errors": errs}
        finally:
            if cleanup is not None:
                cleanup.unlink(missing_ok=True)

    async def _export(self, binary: str, project: str, args: GodotArgs) -> dict:
        if not args.preset or not args.output:
            return {"ok": False, "error": "export needs 'preset' and 'output'"}
        out_abs = Path(args.output)
        out_abs = out_abs if out_abs.is_absolute() else Path(project) / args.output
        out_abs.parent.mkdir(parents=True, exist_ok=True)

        # Fennara's dev-addon leaves an autoload in project.godot pointing at a script under
        # addons/fennara/. Ship that as-is and the build either carries the dev addon along, or
        # (if the export preset excludes addons/) carries a dangling autoload reference. Strip
        # it with Fennara's own `prepare-export` first, then ALWAYS put the user's file back
        # byte-for-byte in `finally` — this is their working project and the editor is very
        # likely open on it right now.
        project_cfg = Path(project) / "project.godot"
        try:
            cfg_bytes = project_cfg.read_bytes()
        except OSError:
            cfg_bytes = b""
        fennara_note: str | None = None
        original_bytes: bytes | None = None
        if b"_fennara_game_capture" in cfg_bytes:
            cli = fennara_cli()
            if not cli:
                fennara_note = (
                    "fennara CLI not found (checked GLYPH_FENNARA_CLI, the platform install "
                    "location, and PATH) — exporting with the _fennara_game_capture autoload "
                    "left in place; the build may ship the Fennara development addon.")
            else:
                original_bytes = cfg_bytes  # only back up once we're actually about to touch it
                # `prepare_ok` is the ONE place that answers "did prepare-export actually
                # succeed" — a raised exception (e.g. a non-executable GLYPH_FENNARA_CLI path
                # raising PermissionError) must count as failure explicitly, never fall through
                # a `None`-vs-exit-code membership test that a bogus `prc = None` can satisfy.
                launch_raised = False
                try:
                    prc, pout, perr, ptimed = await self._launch(
                        [cli, "prepare-export", "--project", project], timeout=min(args.timeout_sec, 60))
                except Exception as e:
                    launch_raised, prc, pout, perr, ptimed = True, None, "", str(e), False
                prepare_ok = (not launch_raised) and (not ptimed) and prc in (0, None)
                if not prepare_ok:
                    detail = (perr or pout or "").strip()[-300:]
                    fennara_note = (
                        "fennara prepare-export failed"
                        + (f" (exit={prc}, timed_out={ptimed})" if not detail else f": {detail}")
                        + " — exporting with the _fennara_game_capture autoload left in place.")
                else:
                    fennara_note = ("Temporarily removed the Fennara (_fennara_game_capture) "
                                     "autoload from project.godot for this build.")

        try:
            rc, out, err, timed = await self._launch(
                [binary, "--headless", "--path", project, "--export-release", args.preset, str(out_abs)],
                timeout=args.timeout_sec)
            ok = (not timed) and rc in (0, None) and out_abs.exists()
            result = {"ok": ok, "timed_out": timed, "exit_code": rc,
                      "output_path": str(out_abs) if ok else None, "log": (out + "\n" + err)[-6000:]}
            if fennara_note is not None:
                result["fennara_autoload"] = fennara_note
            return result
        finally:
            # Must not depend on the export subprocess above having exited cleanly — a timeout,
            # an exception, anything: the user's project.godot goes back exactly as it was.
            # Written to a temp file in the same directory and atomically swapped in with
            # os.replace so a crash or a full disk mid-write can never leave a TRUNCATED
            # project.godot behind (a plain write_bytes could).
            if original_bytes is not None:
                tmp = project_cfg.with_name(f"{project_cfg.name}.glyph_restore_{uuid.uuid4().hex}")
                tmp.write_bytes(original_bytes)
                os.replace(tmp, project_cfg)

    async def _render(self, binary: str, project: str, args: GodotArgs) -> dict:
        scene = args.scene or "res://" + (self._info(project).get("main_scene") or "").removeprefix("res://")
        if not scene or scene == "res://":
            return {"ok": False, "error": "render needs a 'scene' (or a project main scene)"}
        scene_res = self._scene_res(project, scene)
        tmp_dir = Path(project) / ".glyph_tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        out_png = tmp_dir / f"__render_{uuid.uuid4().hex}.png"
        harness = tmp_dir / f"__cap_{uuid.uuid4().hex}.gd"
        wait = max(2, min(args.frames, 30))
        harness.write_text(_RENDER_HARNESS.format(
            scene=json.dumps(scene_res), out=json.dumps(str(out_png)), wait=wait), encoding="utf-8")
        try:
            # REAL renderer (no --headless) — the dummy renderer produces no frames. A Godot window
            # briefly appears. GLYPH_RENDER_OUT mirrors the target path (Godot ignores it; handy for tooling).
            rc, out, err, timed = await self._launch(
                [binary, "--path", project, "--script", str(harness), "--quit-after", str(wait + 10)],
                timeout=args.timeout_sec, env={"GLYPH_RENDER_OUT": str(out_png)})
            if not out_png.exists():
                return {"ok": False, "timed_out": timed, "exit_code": rc,
                        "error": "render produced no image — check the log (a script error in the project, "
                                 "a bad scene path, or no display session for the real renderer)",
                        "log": (out + "\n" + err)[-3000:]}
            b64 = base64.b64encode(out_png.read_bytes()).decode("ascii")
            return {"ok": True, "scene": scene_res, "screenshot_b64": b64,
                    "note": "rendered with the real renderer (a Godot window appears briefly)"}
        finally:
            harness.unlink(missing_ok=True)
            out_png.unlink(missing_ok=True)
