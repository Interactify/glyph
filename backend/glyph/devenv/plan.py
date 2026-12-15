"""Derive a dev-environment plan from the repo's OWN files.

The governing rule: do not invent what the repo already declares. `.glyph/dev-env.yaml` exists only
to supply what detection cannot know — that a watch process belongs inside a container, say — and
holds only that delta, keyed by service name."""
from __future__ import annotations

import json
import os
import shlex
import sys
from dataclasses import dataclass, field
from pathlib import Path

from glyph.devenv.ports import declared_port, port_from_script, published_port
from glyph.project_dirs import godot_project_dirs
from glyph.plugins.godot.tool import default_binary

DEFAULT_TIMEOUT = 60
MAKE_TARGETS = ("dev", "up", "start")   # name-matching only — never infer intent from arbitrary targets
# Every filename docker itself accepts for a compose file. Detecting only `docker-compose.yml` means a
# repo using the modern `compose.yaml` looks like it has no containers at all. First one present wins,
# in docker's own precedence order.
COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")


@dataclass
class Service:
    name: str
    where: str                       # "compose" | "host" | "in-container"
    start: str
    # the repository this service runs in — stamped by resolve_plan, never implied by a caller-held
    # working_dir (see resolve_project_plan below)
    root: str = ""
    part: str = ""                   # which part it came from; "" for the single-part convention
    container: str = ""
    ready: dict = field(default_factory=dict)
    stop: str = ""
    source: str = "detected"         # "detected" | "declared"
    port: int = 0                    # host port the REPO declares — 0 when it declares none
    # The Godot project this editor service opens — "" for every other service. Set only by the
    # Godot detector, and the one field editor lookups match on: by path, never by service name.
    godot_root: str = ""
    # What the PROJECT declares may run in this service's place when the whole system starts for a
    # test (`.glyph/dev-env.yaml` `stand_in:` — keys start/ready/why). Empty when it declares none,
    # and Glyph never supplies one. The dev plan never uses it; `resolve_plan(for_test=True)` does.
    stand_in: dict = field(default_factory=dict)
    stand_in_why: str = ""


STAND_IN_KEYS = ("start", "ready", "why")


def _parse_stand_in(raw) -> tuple[dict, str]:
    """`(stand_in, "")` for a well-formed `stand_in:` value, else `({}, <why not>)`. Never a partial
    stand-in: one wrong key and the entry has none."""
    if not isinstance(raw, dict):
        return {}, "is not a mapping (it takes start, ready, why)"
    unknown = [str(k) for k in raw if k not in STAND_IN_KEYS]
    if unknown:
        return {}, f"`{unknown[0]}` is not part of a stand-in (it takes start, ready, why)"
    start = raw.get("start")
    if not isinstance(start, str) or not start.strip():
        return {}, "has no `start` — the command that runs in the service's place"
    ready = raw.get("ready")
    if ready is not None and not isinstance(ready, dict):
        return {}, "has a `ready` that is not a mapping"
    why = raw.get("why", "")
    if not isinstance(why, str):
        return {}, "has a `why` that is not text"
    out = {"start": start.strip(), "ready": _with_timeout(ready or {}), "why": why.strip()[:200]}
    return out, ""


def _with_timeout(ready: dict) -> dict:
    return {**ready, "timeout": ready.get("timeout", DEFAULT_TIMEOUT)} if ready else {}


def _make_targets(text: str) -> list[str]:
    """Target names at column 0 (recipe lines are tab/space-indented) that exactly match one of
    MAKE_TARGETS. No inference beyond that — an arbitrary target name is never guessed at.

    A line is only a rule header when its colon is a rule colon, not an assignment operator (`:=`,
    `?=`, `+=`, plain `=`) — the text before the first `:` must not contain `=`, and the character
    right after the first `:` must not be `=`. Special targets such as `.PHONY` are declarations,
    not rules of their own, so any target field starting with `.` is skipped."""
    found: list[str] = []
    for line in text.splitlines():
        if not line or line[0] in (" ", "\t") or line.lstrip().startswith("#"):
            continue
        if ":" not in line:
            continue
        head, rest = line.split(":", 1)
        if "=" in head or rest.startswith("="):
            continue
        target = head.strip()
        if target.startswith("."):
            continue
        if target in MAKE_TARGETS and target not in found:
            found.append(target)
    return found


def _procfile_entries(text: str) -> list[tuple[str, str]]:
    """`name: command` lines, in file order. Blank lines and `#` comments are ignored."""
    out: list[tuple[str, str]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        name, cmd = line.split(":", 1)
        name, cmd = name.strip(), cmd.strip()
        if name and cmd:
            out.append((name, cmd))
    return out


def detect_services(working_dir: str) -> list[Service]:
    """What the repo itself says. Absent files yield nothing — never a guess."""
    base = Path(working_dir or ".")
    out: list[Service] = []
    compose = next((base / n for n in COMPOSE_FILES if (base / n).is_file()), None)
    if compose is not None:
        import yaml
        try:
            parsed = (yaml.safe_load(compose.read_text(encoding="utf-8")) or {}).get("services") or {}
        except Exception:
            parsed = {}
        if not isinstance(parsed, dict):
            parsed = {}                  # a `services:` that is not a mapping describes no services
        for n, conf in parsed.items():
            # The published host port is RECORDED, not promoted to a readiness kind: `check_ready`
            # resolves exactly one kind and tests `port` before `compose_healthy`, so a `port` key
            # here would replace the container health check — and a database publishing 5432 would
            # then never answer an HTTP smoke and would time out where it is ready in a second.
            out.append(Service(name=n, where="compose", start=f"docker compose up -d {n}",
                               stop=f"docker compose stop {n}",
                               ready=_with_timeout({"compose_healthy": n}),
                               port=published_port((conf or {}).get("ports")
                                                   if isinstance(conf, dict) else None)))
    pkg = base / "package.json"
    if pkg.is_file():
        try:
            scripts = (json.loads(pkg.read_text(encoding="utf-8")).get("scripts") or {})
        except (ValueError, OSError):
            scripts = {}
        if "dev" in scripts:
            # In memory, never on disk: `.glyph/dev-env.yaml` is the user's file and stays theirs.
            # A port the repo does not state stays 0 — there is no default-port table to fall back
            # on, because a wrong port is worse than no port (spec §3.1).
            port = declared_port(working_dir, str(scripts.get("dev") or ""))
            out.append(Service(name="dev", where="host", start="npm run dev", port=port,
                               ready=_with_timeout({"port": port}) if port else {}))
    makefile = base / "Makefile"
    if makefile.is_file():
        try:
            text = makefile.read_text(encoding="utf-8")
        except OSError:
            text = ""
        for target in _make_targets(text):
            # A make recipe's body is never read (MAKE_TARGETS matches names only), so a target
            # states no port and none is invented for it.
            out.append(Service(name=target, where="host", start=f"make {target}"))
    procfile = base / "Procfile"
    if procfile.is_file():
        try:
            text = procfile.read_text(encoding="utf-8")
        except OSError:
            text = ""
        for name, cmd in _procfile_entries(text):
            port = port_from_script(cmd)
            out.append(Service(name=name, where="host", start=cmd, port=port,
                               ready=_with_timeout({"port": port}) if port else {}))
    godot_dirs = godot_project_dirs(str(base))
    godot = default_binary() if godot_dirs else None
    for sub, gdir in godot_dirs:
        # A Godot project's dev environment IS its editor: Fennara's tools route through a
        # connected editor, so nothing else in this repo can stand in for it. No Godot on the
        # machine yields no service — same contract as every detector above.
        #
        # The project may be one folder down (glyph/project_dirs.py). Then the editor opens THAT
        # folder — `--path` on a folder without project.godot shows Godot's Project Manager, and
        # Fennara never binds — and its name says which folder, so two games in one project are
        # two editors. A project.godot at the root keeps the plain name existing rows use.
        if godot:
            gdir = os.path.realpath(gdir)
            out.append(Service(
                name="godot-editor" if not sub else f"{sub}/godot-editor",
                where=editor_where(),
                start=editor_command(godot, gdir),
                root=gdir, godot_root=gdir,
                # 180s, not the 60s default: a first open imports the whole project before the
                # addon can connect, and a timeout here reads as "no editor" to every caller.
                ready=_with_timeout({"fennara": gdir, "timeout": 180})))
    return out


def app_bundle(binary: str) -> str:
    """The `.app` bundle a macOS binary lives in, or "" — `/Applications/Godot.app/Contents/MacOS/
    Godot` -> `/Applications/Godot.app`. `open -a` wants the bundle, never the executable."""
    marker = ".app/Contents/MacOS/"
    i = (binary or "").find(marker)
    return binary[:i + 4] if i > 0 else ""


def editor_where() -> str:
    """`"app"` on macOS, `"host"` elsewhere. An `"app"` service is started detached and never gets a
    tmux window — see `editor_command` for the measurement that forces this."""
    return "app" if sys.platform == "darwin" and app_bundle(default_binary() or "") else "host"


def editor_command(godot: str, base: str) -> str:
    """How to open the Godot editor so Fennara can actually reach it.

    MEASURED on macOS 2026-09-06, same machine, same project, twice: launched inside a tmux window
    the daemon comes up but `fennara_status` still reports `Godot plugin: not connected` and
    `Connected projects: 0` — after SEVEN MINUTES. Launched as an ordinary macOS app with
    `open -a`, the same status reads `Godot plugin: connected / Active project: uogame` within ten
    seconds. A Godot started from a terminal session is not fully an app to the window server, and
    Fennara's editor plugin never binds the project.

    That is not a detail: every other dev-env service is a tmux window, and an editor that never
    binds is an editor Fennara cannot use — so Glyph would open one, wait out the 180s readiness
    budget, and report a dead daemon it had just "fixed".

    Elsewhere the binary is run directly, exactly as before; the failure is specific to macOS app
    activation and there is no measurement saying otherwise for Linux."""
    bundle = app_bundle(godot) if sys.platform == "darwin" else ""
    if bundle:
        # -n: a NEW instance. `open -a` hands the arguments to a Godot that is already running —
        # the Project Manager, or another project's editor — and this project never opens.
        return f"open -n -a {shlex.quote(bundle)} --args --path {shlex.quote(base)} --editor"
    return f"{shlex.quote(godot)} --editor --path {shlex.quote(base)}"


def load_override(working_dir: str) -> list[Service]:
    """`.glyph/dev-env.yaml`, or [] when absent or unreadable — a broken override must not stop you
    from starting an environment the repo can already describe."""
    return _load_override(working_dir)[0]


def _load_override(working_dir: str) -> tuple[list[Service], set[str]]:
    """The declared services, plus the names of the entries that carry a `stand_in` key and no
    `start` — those ATTACH to the detected service of that name instead of replacing it, even when
    the stand-in itself is malformed (a typo in a stand-in must not erase the service's command)."""
    path = Path(working_dir or ".") / ".glyph" / "dev-env.yaml"
    if not path.is_file():
        return [], set()
    import yaml
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return [], set()
    if not isinstance(data, dict):
        return [], set()
    out = []
    attach: set[str] = set()
    for raw in (data.get("services") or []):
        if not isinstance(raw, dict) or not raw.get("name"):
            continue
        stand_in = _parse_stand_in(raw["stand_in"])[0] if "stand_in" in raw else {}
        if "stand_in" in raw and not str(raw.get("start") or ""):
            attach.add(str(raw["name"]))
        out.append(Service(name=str(raw["name"]), where=str(raw.get("where") or "host"),
                           start=str(raw.get("start") or ""), container=str(raw.get("container") or ""),
                           ready=_with_timeout(raw.get("ready") or {}),
                           stop=str(raw.get("stop") or ""), source="declared", stand_in=stand_in))
    return out, attach


def override_problems(working_dir: str) -> list[str]:
    """Every stand-in problem in this repository's `.glyph/dev-env.yaml`, one sentence each.

    `load_override` swallows errors on purpose (a broken override must not stop the person's
    environment); this is where they become visible, so a stand-in the project MEANT to declare is
    never silently not used. Never raises."""
    try:
        path = Path(working_dir) / ".glyph" / "dev-env.yaml" if working_dir else None
        if path is None or not path.is_file():
            return []
        import yaml
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception as e:
            first = (str(e).strip().splitlines() or [""])[0]
            return [f".glyph/dev-env.yaml cannot be read, so no stand-in in it is used ({first})."]
        if not isinstance(data, dict):
            return [".glyph/dev-env.yaml is not a mapping, so no stand-in in it is used."]
        detected = None
        out: list[str] = []
        for raw in (data.get("services") or []):
            if not isinstance(raw, dict) or "stand_in" not in raw:
                continue
            name = str(raw.get("name") or "?")
            stand_in, why = _parse_stand_in(raw["stand_in"])
            if why:
                sentence = why if why.startswith("`") else f"it {why}"
                out.append(f"The stand-in for {name} is not used: {sentence}.")
                continue
            if not str(raw.get("start") or ""):
                if detected is None:
                    detected = {s.name for s in detect_services(working_dir)}
                if name not in detected:
                    out.append(f"The stand-in for {name} is not used: {name} declares no start and "
                               "no service of that name is found in this repository.")
        return out
    except Exception as e:                                    # never raises — a problem, not a crash
        return [f".glyph/dev-env.yaml could not be checked ({type(e).__name__})."]


def _as_stand_in(svc: Service) -> Service:
    """The test-run replacement for a service whose project declared a stand-in. Same name, so gap
    rows, results and logs address the same service in both plans."""
    start = svc.stand_in["start"]
    return Service(name=svc.name, where="host", start=start, root=svc.root, part=svc.part,
                   ready=dict(svc.stand_in.get("ready") or {}), source="stand-in",
                   port=port_from_script(start), stand_in=dict(svc.stand_in),
                   stand_in_why=str(svc.stand_in.get("why") or ""))


def resolve_plan(working_dir: str, *, for_test: bool = False) -> list[Service]:
    """Detected services, with any declared service of the same name replacing it. Declared services
    with no detected counterpart are appended. File order is start order.

    Every service returned here is stamped with the directory it was resolved from (`Service.root`)
    — the one place that happens, so nothing downstream has to keep threading `working_dir`
    alongside a `Service` just to know where to run it.

    An entry that declares a `stand_in` and no `start` ATTACHES the stand-in to the detected service
    of that name, which is otherwise kept whole. With `for_test=True` every service carrying a
    stand-in is replaced by it (`source="stand-in"`); without, a stand-in changes nothing."""
    services, attach = _load_override(working_dir)
    declared = {s.name: s for s in services}
    out = []
    for detected in detect_services(working_dir):
        chosen = declared.pop(detected.name, None)
        if chosen is None:
            out.append(detected)
            continue
        if chosen.name in attach:
            detected.stand_in = chosen.stand_in
            out.append(detected)
            continue
        # A declared override of a detected service keeps WHERE the detected one runs unless it
        # says otherwise: an override of a subfolder editor that dropped its Godot folder made the
        # restarter look for the editor in the game folder and stop and check it in the repository.
        chosen.root = chosen.root or detected.root
        chosen.godot_root = chosen.godot_root or detected.godot_root
        out.append(chosen)
    for leftover in declared.values():
        if leftover.name in attach:
            leftover.stand_in = {}     # attaches to nothing — `override_problems` names it
        out.append(leftover)
    for svc in out:
        # A detector that knows better keeps its own root: the Godot editor runs in the Godot
        # folder, which may be one below the repository this plan was resolved from.
        svc.root = svc.root or working_dir
    if for_test:
        out = [_as_stand_in(s) if s.stand_in else s for s in out]
    return out


def parts_without_services(parts: list[tuple[str, str]], services: list[Service]) -> list[str]:
    """The usable parts (non-empty root) that contributed no service, in `parts` order. One usable
    part follows the single-part convention (no `svc.part`), so for it the check is "no services"."""
    usable = [(str(n), str(r)) for n, r in (parts or []) if str(r or "").strip()]
    if len(usable) == 1:
        return [usable[0][0]] if not services else []
    have = {s.part for s in services}
    return [n for n, _r in usable if n not in have]


def resolve_project_plan(parts: list[tuple[str, str]], *, for_test: bool = False) -> list[Service]:
    """A project's dev environment is the UNION of every part's own `resolve_plan` — running the
    API, the render node and the socket server together is what the environment IS, each in its own
    repository (`Service.root`). `parts` is `(name, root_dir)` pairs, the same shape
    `server._resolve_project_parts` takes and returns from — see that function's docstring for why a
    project's parts are resolved exactly once and handed down, never re-derived here.

    THE SINGLE-PART RULE (mirrors `server._resolve_project_parts`): after dropping parts with no
    usable root, exactly one usable part reduces BYTE-IDENTICALLY to `resolve_plan` on that one
    root — same service names, no `<part>/` prefix — regardless of what that lone part happens to
    be named. This is deliberate, not an oversight: it is what lets an environment started before
    this function existed still be found and stopped by name (`db.list_processes()['service']` was
    written under the old, unqualified names).

    Two or more usable parts are a genuine multi-repository solution, and only there do names need
    to say which repository they're in: two repos' own `npm run dev` both detect as a service named
    "dev", and a tmux window name must be unique within the one session both share. Each such
    service's name becomes `"<part>/<service>"` — the same `<part>/<path>` addressing
    `server._project_path` already uses, for the same reason. Nothing downstream ever splits
    that name back apart; it is used, whole, as the one identity `start_environment`,
    `stop_environment`, `environment_status` and the output route all agree on."""
    usable = [(str(n), str(r)) for n, r in (parts or []) if str(r or "").strip()]
    if len(usable) == 1:
        return resolve_plan(usable[0][1], for_test=for_test)
    part_roots = {os.path.realpath(r) for _n, r in usable}
    seen_godot: set[str] = set()
    out: list[Service] = []
    for name, root in usable:
        for svc in resolve_plan(root, for_test=for_test):
            if svc.godot_root:
                # One Godot folder, one editor. A folder can be reachable twice — registered as its
                # own part AND found one level below another part — and two editor services on one
                # folder is two editors on one project. The part registered AT the folder keeps it.
                g = os.path.realpath(svc.godot_root)
                if (g in part_roots and os.path.realpath(root) != g) or g in seen_godot:
                    continue
                seen_godot.add(g)
            svc.part = name
            svc.name = f"{name}/{svc.name}"
            out.append(svc)
    return out


def editor_root(svc: Service) -> str:
    """The Godot folder an editor service opens: its `godot_root`, else what its Fennara readiness
    waits on (a declared service), else where it runs. The one rule every editor lookup uses."""
    return svc.godot_root or str((svc.ready or {}).get("fennara") or "") or svc.root
