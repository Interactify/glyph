"""Best-effort target-engine detection + the skill/tool gating decision (pure).

Used so a Godot-only skill/tool cannot bleed into a non-Godot (e.g. Unreal)
project, and vice versa. Deterministic and cheap; callers treat '' as
'unknown → do not gate'. The ONLY place engines are enumerated is `_ENGINE_NAMES`.
"""
from __future__ import annotations

import os
import re
import shlex

GODOT_TOOL = "godot"
GODOT_SKILL = "Building a Godot game"
UNREAL_SKILL = "Building in Unreal Engine"

# The role hint for a Godot project on the Fennara backend — injected into EVERY run in that
# project (main run and, through the role, every sub-run), whether or not a skill is loaded or a
# planning phase is active. That makes it the one thing that is always there, which is why the
# intent -> tool map lives here and not only in the godot-game skill or the tree-phase paragraph
# (plan_phases.GODOT_FENNARA_VERIFICATION) — those only fire when a skill is loaded / a tree is
# being written. The old text named CATEGORIES ("scene inspection, editing, diagnostics and
# screenshots") and pointed at mcp_search/mcp_call as if every tool had to be discovered, even
# though six of the ten are pinned as native tools already (plugins.godot.provision.DEFAULT_PINNED). A real
# run needed Godot input actions — `project_settings` was sitting right in its tool list — and it
# still burned three minutes on a hanging `godot --headless -s script` and was about to
# hand-splice `project.godot` (which triggers Godot's own reload prompt and drops Fennara's
# daemon — see `is_godot_editor_path`). Naming the CATEGORY was not enough; only naming the TOOL
# closes that gap.
#
# `project_settings`, `runtime_session`, `runtime_script`, `get_class_info` and
# `get_node_properties` are NOT pinned — they exist only behind `mcp_search`/`mcp_call`. Rather
# than split the map into "pinned" vs "unpinned" lists (which would make the model memorise which
# group each of the ten names falls into before it could use any of them), the reachability rule
# is stated ONCE, up front, and applies uniformly: not in your tool list -> mcp_search it, then
# mcp_call it. Wording shared with `godot-game/SKILL.md` and `plan_phases.GODOT_FENNARA_
# VERIFICATION` uses the same vocabulary as those two ("never hand-edit project.godot", "the one
# thing Fennara cannot do", "goes behind the editor's back") rather than a third phrasing of the
# same rule. Kept as a tight arrow-mapping, not prose, because this rides in the role on every
# single turn.
GODOT_FENNARA_ROLE_HINT = (
    "This Godot project is driven through Fennara over MCP — never the command line, and never "
    "a hand-edit of project.godot. Match the job to the tool; if a name below is not in your "
    "tool list, `mcp_search` it and call it with `mcp_call`:\n"
    "- write or edit a script (.gd/.gdshader) → `write_or_update_file` — returns diagnostics "
    "in the same result; writing the file yourself goes behind the editor's back.\n"
    "- parse/type/reference-check a script → `script_diagnostics`\n"
    "- see what a scene contains → `get_scene_tree`, `get_node_properties`\n"
    "- change a scene's structure → `run_scene_edit_script`\n"
    "- check a scene is sound → `validate_scene`\n"
    "- see how a scene looks → `screenshot_scene`\n"
    "- run it and observe behaviour → `runtime_session` + `runtime_script`\n"
    "- project settings, autoloads, input actions → `project_settings`\n"
    "- what a Godot class actually offers → `get_class_info`\n"
    "- produce a build → the `godot` tool's `export` — the one thing Fennara cannot do"
)

# name-as-it-appears (lowercased) → canonical engine. Longer names first so
# "unreal engine" is considered before the bare "unreal" (both map to unreal anyway).
_ENGINE_NAMES: list[tuple[str, str]] = [
    ("unreal engine", "unreal"),
    ("unreal", "unreal"),
    ("unity", "unity"),
    ("godot", "godot"),
]


def _fs_engine(work_cwd: str) -> str:
    """Authoritative filesystem marker in the working dir. Failure-safe.

    Unreal only at the root. Godot at the root or one folder down (`project_dirs`, the rule the
    editor and Fennara provisioning use): a project whose game lived in `game/` read as no engine
    at all, so the run got no Fennara hint, no write guard, and a Godot shell check went through."""
    try:
        entries = os.listdir(work_cwd)
    except OSError:
        return ""
    if any(e.lower().endswith(".uproject") for e in entries):
        return "unreal"
    if "project.godot" in entries:
        return "godot"
    from glyph.project_dirs import godot_project_dirs
    if godot_project_dirs(work_cwd):
        return "godot"
    return ""


def _text_engine(text: str) -> str:
    """First engine named in the text (word-boundary match, so 'community' is not 'unity').
    Ambiguity (Godot + a non-Godot engine) resolves to the non-Godot engine."""
    low = (text or "").lower()
    found: list[str] = []
    for needle, engine in _ENGINE_NAMES:
        if engine in found:
            continue
        if re.search(rf"\b{re.escape(needle)}\b", low):
            found.append(engine)
    if not found:
        return ""
    non_godot = [e for e in found if e != "godot"]
    return non_godot[0] if non_godot else found[0]


def detect_engine(work_cwd: str, task_text: str, scope_technology: str) -> str:
    """Return 'godot' | 'unreal' | 'unity' | ''. Filesystem markers win; else task/scope text."""
    fs = _fs_engine(work_cwd or "")
    if fs:
        return fs
    return _text_engine(f"{task_text or ''} {scope_technology or ''}")


def gate_for_engine(engine: str, backend: str = "both") -> tuple[set[str], set[str]]:
    """(extra tools, extra skills) to disable for a detected engine.

    `backend` is the user's Godot backend choice ("both" | "fennara" | "cli"). Note what it does
    NOT do: even on "fennara" the `godot` tool stays registered, because Fennara has no export
    path and removing the tool outright would make a Godot project unshippable. The tool is
    narrowed to `export` instead — see `build_registry`.
    """
    if engine and engine != "godot":
        return {GODOT_TOOL}, {GODOT_SKILL}
    if engine == "godot":
        return set(), {UNREAL_SKILL}
    return set(), set()


def godot_location_hint(work_cwd: str, backend: str = "both") -> str:
    """Where the Godot project is, when it is not the working directory — '' when it is.

    The run works from the project folder, but Godot's `res://`, the editor and Fennara are all
    rooted in the Godot folder. Unsaid, a model writes `res://game/player.gd`, a check for
    `scenes/main.tscn` that can never exist, or a second project.godot at the root."""
    from glyph.project_dirs import godot_project_dirs
    dirs = [sub for sub, _ in godot_project_dirs(work_cwd or "") if sub]
    if not dirs:
        return ""
    if len(dirs) == 1:
        d = dirs[0]
        tools = "Fennara and `godot` tool paths" if backend != "cli" else "`godot` tool paths"
        # On Fennara a scene or script is written through Fennara, never with files — so the example
        # of a working-dir path is a task check, not a file to write.
        example = (f"a task check reads `test -f {d}/scenes/main.tscn`" if backend == "fennara"
                   else f"write `{d}/scenes/main.tscn` there")
        return (f"The Godot project is the `{d}/` folder inside the working directory. `res://` and "
                f"{tools} are relative to `{d}/`; files, shell and task-check paths are relative to "
                f"the working directory, so {example}. Do not create another project.godot.")
    listed = ", ".join(f"`{d}/`" for d in dirs)
    return (f"This working directory holds several Godot projects: {listed}. Say which one you mean "
            f"(the `godot` tool's `path`), and remember `res://` is relative to that folder.")


#: How the editor gets opened — said once, because a model left to work it out tried `open -a Godot`,
#: got Godot's Project Manager instead of the project, and reported the project open.
GODOT_OPEN_EDITOR_HINT = (
    "The Godot editor must be open on this project for Fennara's tools to work. Never launch Godot "
    "yourself (shell, `open -a Godot`): that opens the Project Manager, not the project. Call the "
    "`godot` tool with action \"open_editor\" — Glyph opens the right project folder and waits until "
    "Fennara has connected, and tells you if it could not. A Fennara tool that finds the editor "
    "closed opens it the same way.")


def engine_role_hint(engine: str, backend: str = "both", work_cwd: str = "",
                     fennara_installed: bool = False) -> str:
    """A role addition steering a run to the right engine tools. '' when none is needed. One line
    for every case except Godot-on-Fennara, where it is the intent -> tool map in
    `GODOT_FENNARA_ROLE_HINT` plus how the editor is opened; and for any Godot project that is not
    the working directory itself, where it is."""
    if engine == "godot":
        from glyph.project_dirs import godot_project_dirs
        parts = []
        on_disk = godot_project_dirs(work_cwd or "")
        # The open-editor sentence only where there is an editor to open and Fennara could use it: a
        # task that merely MENTIONS Godot, or a project without the addon, would be told to open an
        # editor that Fennara then never connects to.
        openable = any(os.path.isdir(os.path.join(g, "addons", "fennara")) for _s, g in on_disk)
        if backend == "fennara":
            parts.append(GODOT_FENNARA_ROLE_HINT)
            if openable:
                parts.append(GODOT_OPEN_EDITOR_HINT)
        elif backend == "both" and fennara_installed and openable:
            # The default backend, on a machine where Fennara is there to be used — the case where a
            # run tried `open -a Godot` because nothing had told it how the editor gets opened.
            parts.append(GODOT_OPEN_EDITOR_HINT)
        where = godot_location_hint(work_cwd, backend)
        if where:
            parts.append(where)
        return "\n\n".join(parts)
    if not engine:
        return ""
    hint = (f"This project targets {engine} (a non-Godot game engine). Use the MCP tools "
            "(mcp_search/mcp_call) for engine work; the `godot` tool is not available here.")
    if engine == "unreal":
        hint += f" Load the '{UNREAL_SKILL}' skill with `skills`."
    return hint


def is_godot_fennara(engine: str, backend: str = "both") -> bool:
    """True for exactly one cell of the (engine, backend) matrix: a Godot project on the Fennara
    backend — where the `godot` tool is narrowed to `export` and real verification goes through
    Fennara's MCP tools instead of the CLI. False for "cli" (the CLI is the only path) and for
    "both" (the CLI is still a genuinely valid check there), and false for every non-Godot engine.

    Named and tested on its own, not inlined at the call site, because it is the entire gate
    between the planner's Fennara-specific verification paragraph
    (plan_phases.GODOT_FENNARA_VERIFICATION) firing and silently never firing again — a flipped
    operator or a shadowed local at the call site would otherwise cost the paragraph with every
    test still green."""
    return engine == "godot" and backend == "fennara"


#: Prose markers for "this is checked from the Godot command line". Deliberately plain substrings:
#: this reads a human sentence in a task's `acceptance`, not a shell command, so `invokes_godot_binary`
#: (which asks about command position) cannot answer it.
GODOT_CLI_VERIFICATION_MARKERS = ("--check-only", "headless", "godot --", "godot -s")


def names_godot_cli_verification(text: str) -> bool:
    """Does this prose gate something on the Godot COMMAND LINE?

    Over-flagging is the cheap direction and is chosen on purpose. A false positive costs the
    planner one rewrite of a sentence; a false negative ships a plan whose gate cannot be run at
    all, and that cost is a run dying hours in against an acceptance no allowed tool can satisfy —
    measured on a real plan, where 11 of 53 tasks were gated on `--check-only` or "headless".

    `headless` is matched even though `godot --headless --export-release` is a legitimate export
    invocation: the two real export tasks in that plan each paired a lawful export with an unlawful
    "opens cleanly in the editor headless" check, so exempting a line for naming export would have
    cleared exactly the lines that needed flagging. The problem text names export as the exception
    instead, which is where a human-readable exception belongs."""
    low = (text or "").lower()
    return any(m in low for m in GODOT_CLI_VERIFICATION_MARKERS)


def _has_word(text: str, word: str) -> bool:
    """Whole-token match that tolerates the '+' in 'c++' (which regex \\b mishandles)."""
    return re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", text) is not None


def records_scripting_choice(technology_value: str) -> bool:
    """True when the technology text names a scripting approach (Blueprint / C++ / both)."""
    low = (technology_value or "").lower()
    return any(_has_word(low, w) for w in ("blueprint", "c++", "cpp", "both"))


def _scope_permits_cpp(technology_value: str) -> bool:
    low = (technology_value or "").lower()
    return any(_has_word(low, w) for w in ("c++", "cpp", "both"))


def is_cpp_conversion_path(path: str) -> bool:
    """True for writes that create/extend a C++ module: *.Target.cs, *.Build.cs, or a
    C++ source under a Source/ directory."""
    low = (path or "").replace("\\", "/").lower()
    if low.endswith(".target.cs") or low.endswith(".build.cs"):
        return True
    if low.startswith("source/") or "/source/" in low:
        return low.endswith((".cpp", ".h", ".hpp"))
    return False


def is_godot_editor_path(path: str) -> bool:
    """True for a file the Godot editor tracks import/reload state for: a direct write to one of
    these (bypassing the editor) is what triggers Godot's "project changed on disk — reload?"
    prompt, and on a Fennara-backed project that reload drops Fennara's native-extension daemon
    connection. Deliberately narrow — `.gd`/`.tscn`/`.tres`/`.gdshader` and `project.godot` itself,
    NOT every file in a Godot project: READMEs, CI config, `.md` notes and asset sources have no
    editor import state, and refusing those would be wrong. Nor anything under a hidden folder
    (`.fennara/tmp`, `.godot/`): Godot's filesystem scan skips those, and 15 writes into
    `.fennara/tmp` around the old refusal had no effect on the editor (26/9 review)."""
    low = (path or "").replace("\\", "/").lower()
    if any(part.startswith(".") and part not in (".", "..") for part in low.split("/")[:-1]):
        return False
    name = low.rsplit("/", 1)[-1]
    if name == "project.godot":
        return True
    return low.endswith((".gd", ".tscn", ".tres", ".gdshader"))


# --- Godot shell-invocation detection ------------------------------------------------------
#
# This is the ONE place that decides whether a shell command string INVOKES the Godot binary.
# It used to live only in `glyph.agent.plan_guard` (for a task's machine `checks`); `ShellTool`
# (glyph.tools.shell) needs the exact same judgment for the exact same underlying reason — a
# shell command that shells out to Godot directly bypasses Fennara just as completely as a
# `checks` entry does, and GodotTool's own narrowing to `export` (see godot.py's
# `_FENNARA_REPLACEMENT`) is pointless if `shell` can still do everything the other two doors
# were closed for. Splitting the predicate into two copies would let them drift — exactly what
# has already happened twice in this project's history with other duplicated rules (the engine-
# name list, before `_ENGINE_NAMES` centralized it here). Only the REFUSAL MESSAGE differs
# between callers — a task check and a live shell command warrant different advice — so each
# keeps its own message; this module owns only the "did it invoke Godot" question.

# Godot-exclusive CLI flags: essentially never appear in an unrelated tool's invocation, so any
# one of these alone is enough signal.
_EXCLUSIVE_GODOT_FLAGS = ("--check-only", "--export-release", "--quit-after")

# Generic-looking flags Godot also happens to use — only trusted when BOTH are present together,
# since either alone is common enough elsewhere to produce false positives.
_PAIRED_GODOT_FLAGS = ("--headless", "--path")

# Bare executable names for the Godot binary across the shapes actually seen: the macOS app
# bundle's binary (always spelled "Godot"), the Linux/PATH names, and their Windows counterparts.
_GODOT_BINARY_NAMES = ("godot", "godot4", "godot.exe", "godot4.exe")

# Shell tokens made up entirely of these characters are operators (";" "&" "&&" "|" "||" "("
# ")" "<" ">"), not words — they mark where a new COMMAND begins.
_OPERATOR_CHARS = frozenset(";&|()<>")


def _shell_command_words(cmd: str) -> list[str]:
    """Tokenize a shell command the way a shell would: quotes are respected (so a quoted string
    like "hello godot world" stays one token, not three), and ;()|&< etc. split into their own
    tokens. Never raises — an unparseable command (e.g. mismatched quotes) falls back to a plain
    whitespace split rather than blowing up a planning tool call."""
    try:
        lexer = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        return list(lexer)
    except ValueError:
        return cmd.split()


# A leading `NAME=value` token (`FOO=bar godot ...`, `ENV1=v1 ENV2=v2 godot ...`) is a shell
# assignment PREFIX, not the command — the real command word is whatever follows it. Anchored at
# the start so this never matches an argument like `--path=tests/godot`: that token starts with
# "-", not an identifier, so it is never mistaken for a prefix — the distinguishing question is
# whether the "=" token sits BEFORE the command word (a prefix) or IS an argument TO it.
_ASSIGNMENT_PREFIX_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')


def _command_position_words(cmd: str) -> list[str]:
    """The subset of `cmd`'s tokens that sit in COMMAND position: the first REAL command word of
    the whole string, or the first one after a shell operator (";", "&&", "||", "|", a newline) —
    skipping over any leading `NAME=value` assignment prefixes first (`FOO=bar godot ...` and
    `ENV1=v1 ENV2=v2 godot ...` both land on "godot", not on the assignment). An argument VALUE
    ("--path=tests/godot") or an operand to some other command ("test -d /x/godot") is never
    command position — this is what tells apart an invocation of Godot from a path that merely
    mentions it, wherever in the argument list that path sits."""
    # A newline starts a new statement exactly like ";" does; shlex's default whitespace would
    # otherwise absorb it silently and lose that boundary.
    text = (cmd or "").replace("\n", " ; ")
    words: list[str] = []
    at_boundary = True
    for tok in _shell_command_words(text):
        if tok and all(ch in _OPERATOR_CHARS for ch in tok):
            at_boundary = True
            continue
        if at_boundary:
            if _ASSIGNMENT_PREFIX_RE.match(tok):
                continue  # prefix, not the command — boundary stays open for the next token
            words.append(tok)
            at_boundary = False
        # else: an argument to the already-locked-in command word — never command position
    return words


def invokes_godot_binary(cmd: str) -> bool:
    """True when `cmd` INVOKES the Godot binary — in command position, not merely mentioning it
    somewhere in the text. Returns False for an empty/blank command.

    This refuses an INVOCATION, not a mention. Two things keep it that way:
    - Only tokens in COMMAND position are checked against the Godot binary names (see
      `_command_position_words`) — `ls /Users/x/web/godot/foo` (path is an operand to `ls`),
      `test -d /Users/alice/web/godot` (path is an operand to `test`), and `pytest -q
      --path=tests/godot` (the flag VALUE happens to end in "godot") are all left alone, even
      though each contains a token whose last path segment is "godot".
    - Command position also skips a leading shell ASSIGNMENT (`FOO=bar godot ...`, or several in a
      row: `ENV1=v1 ENV2=v2 godot ...`) — an `identifier=value` token sitting BEFORE the command
      word is a prefix to it, not the command itself, so `godot` (the next, non-assignment token)
      is what gets checked. The mirror case, `--path=tests/godot`, is an ARGUMENT VALUE to an
      already-locked-in command (`pytest`) rather than a prefix before one, so it is never even a
      command-position candidate in the first place. Same "=" shape, opposite role, opposite
      answer — position (before vs. after the command word) is what tells them apart, not the "="
      itself.
    - The real captured shape — `GODOT="/Applications/.../Godot"; "$GODOT" --headless ...` — IS
      caught, though not via the token check: `GODOT=...` is itself recognized as an assignment
      prefix (per the point above) and correctly NOT treated as the command word, and `"$GODOT"`
      (the actual command word, first after the ";") doesn't textually contain "godot" — it's a
      variable reference this predicate does not resolve. What still catches it is
      `_EXCLUSIVE_GODOT_FLAGS`/`_PAIRED_GODOT_FLAGS` below: `--check-only` (and independently
      `--headless`+`--path` together) appear in the text regardless of token position. This is a
      real, load-bearing fallback, not a redundancy — see the known gap noted below for where it
      still isn't enough.

    Known, deliberate gap: this is a text predicate over ONE command string, not a shell
    interpreter — it does not unwrap a wrapper that hides the invocation from it, e.g. `bash -c
    "godot --check-only ..."`, a `python3 -c "...subprocess.run(['godot', ...])..."`, or a
    variable reference (`"$GODOT_BIN" --version`) whose assignment used none of the flags below.
    The failure this closes was 37 plain, unwrapped `godot --headless ...` checks; chasing every
    way to launder that call through another interpreter or an unresolved variable would turn a
    guard against an unthinking default into an arms race this predicate isn't positioned to win.
    Left alone on purpose.
    """
    text = cmd or ""
    if not text.strip():
        return False

    for word in _command_position_words(text):
        base = word.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if base.lower() in _GODOT_BINARY_NAMES:
            return True

    # A flag TOKEN, never a substring of the text: `echo "… used as the --check-only stand-in"`
    # carries the flag inside one quoted argument and invokes nothing (26/9 review, a refusal).
    for seg in _command_segments(text):
        toks = {t.lower().split("=", 1)[0] for t in seg}
        if any(flag in toks for flag in _EXCLUSIVE_GODOT_FLAGS):
            return True
        if all(flag in toks for flag in _PAIRED_GODOT_FLAGS):
            return True
    return False


# Flags that pin down WHAT a Godot-invoking shell command is trying to do, so a live shell
# refusal can ROUTE to the Fennara tool that does the same job instead of a bare "no" — see
# `godot_shell_intent`. Unlike `_EXCLUSIVE_GODOT_FLAGS`/`_PAIRED_GODOT_FLAGS` above (which only
# ever turn a "not invoked" into an "invoked" — fail CLOSED, the safe direction for an over-eager
# detector), these flags decide ALLOW ("export") vs REFUSE (everything else). A substring test
# over the whole command string would fail OPEN here: `--export-release` sitting in a trailing
# shell comment, an echoed string, or a chained command's own argument would let a live `--quit-
# after` game launch — the exact incident this guard exists to stop — read as an export and run
# straight through. So these are matched only against the TOKENS of the one segment
# `_godot_invocation_segment` locates as the actual invocation, never the raw text.
_GODOT_EXPORT_FLAGS = ("--export-release", "--export-debug")
_GODOT_CHECK_FLAGS = ("--check-only",)
_GODOT_SCRIPT_FLAGS = ("-s", "--script")


def _command_segments(cmd: str) -> list[list[str]]:
    """Split `cmd` into per-statement token lists at shell operators (";", "&&", "||", "|", a
    newline) — the same boundaries `_command_position_words` walks, but keeping every token of
    each segment (not just its first word), and starting each segment at its own command word (a
    leading `NAME=value` assignment prefix is dropped, exactly as `_command_position_words` drops
    it). A segment is the unit a flag belongs to: `cmd1 --foo && cmd2 --bar` must never let `cmd2`
    answer a question about `cmd1`'s flags, or vice versa — that cross-segment leak is exactly
    what let `cp -s config.gd /tmp/backup.gd && godot --quit-after ...` misread `cp`'s `-s` as
    Godot's own `-s`/`--script` in an earlier version of this scan."""
    text = (cmd or "").replace("\n", " ; ")
    segments: list[list[str]] = []
    current: list[str] = []
    at_boundary = True
    for tok in _shell_command_words(text):
        if tok and all(ch in _OPERATOR_CHARS for ch in tok):
            if current:
                segments.append(current)
            current = []
            at_boundary = True
            continue
        if at_boundary and _ASSIGNMENT_PREFIX_RE.match(tok):
            continue  # prefix, not part of this segment's own command
        current.append(tok)
        at_boundary = False
    if current:
        segments.append(current)
    return segments


def _godot_invocation_segment(cmd: str) -> list[str] | None:
    """The token list of the ONE segment that invokes the Godot binary, or None if none does.

    Prefers a segment whose command word is a literal Godot binary name. Falls back to the same
    exclusive/paired-flag heuristic `invokes_godot_binary` uses for a resolved-variable
    invocation (`"$GODOT" --check-only ...`) — but, unlike that whole-text fallback, scoped to
    ONE segment's own tokens at a time, so a flag that only appears in a shell comment (which
    `_shell_command_words` already strips — see `godot_shell_intent`'s docstring), an echoed
    string, or a DIFFERENT chained command can never be mistaken for this invocation's flags.
    Tokens are compared post-shlex, so a quoted `"--export-release"` passed as a plain argument
    to some other command is a single opaque token there, not textually visible the way it would
    be in raw, unparsed command text.
    """
    segments = _command_segments(cmd)
    for seg in segments:
        if not seg:
            continue
        base = seg[0].rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if base.lower() in _GODOT_BINARY_NAMES:
            return seg
    for seg in segments:
        low_tokens = [t.lower() for t in seg]
        joined = " ".join(low_tokens)
        if any(flag in joined for flag in _EXCLUSIVE_GODOT_FLAGS):
            return seg
        if all(flag in joined for flag in _PAIRED_GODOT_FLAGS):
            return seg
    return None


def opens_godot_app(cmd: str) -> bool:
    """Does `cmd` launch Godot as a macOS app — `open -a Godot`, `open -na "Godot"`, `open
    /Applications/Godot.app`, `open game/project.godot`? Per statement, on the command word and its
    arguments: an `open` of a file or URL that merely has "godot" in its path is not a launch."""
    for seg in _command_segments(cmd or ""):
        words = list(seg)
        while words and (os.path.basename(words[0]) in ("sudo", "env", "nohup", "command", "exec")
                         or _ASSIGNMENT_PREFIX_RE.match(words[0])):
            words.pop(0)
        if not words or os.path.basename(words[0]) != "open":
            continue
        args = words[1:]
        other_app = False        # -a/-b chose something else, or -e/-t/-R/-f opens as text / reveals
        godot_app = False
        project_file = False
        skip = False
        for i, tok in enumerate(args):
            if skip:
                skip = False
                continue
            if tok.startswith("-") and not tok.startswith("--"):
                letters = tok[1:]
                if "a" in letters or "b" in letters:
                    app = args[i + 1] if i + 1 < len(args) else ""
                    skip = True
                    name = os.path.basename(app.rstrip("/")).lower()
                    if name.startswith("godot") or name.startswith("org.godotengine"):
                        godot_app = True
                    else:
                        other_app = True
                if any(ch in letters for ch in "etRf"):
                    other_app = True
                continue
            name = os.path.basename(tok.rstrip("/")).lower()
            if name.endswith(".app") and name.startswith("godot"):
                godot_app = True
            elif name == "project.godot":
                project_file = True
        if godot_app or (project_file and not other_app):
            return True
    return False


def godot_shell_intent(cmd: str) -> str:
    """Classify what a Godot-invoking shell command is trying to do, so a refusal can name the
    Fennara tool that does the same job instead of just saying no. Returns "" when `cmd` does not
    invoke Godot at all (see `invokes_godot_binary`) — the caller should not refuse it on this
    basis. Otherwise one of:

      "export"      — --export-release / --export-debug. The ONE thing Fennara cannot do (it has
                       no export path) — the `godot` tool owns this, so a caller must NOT refuse
                       an "export" command.
      "diagnostics" — --check-only, or -s/--script pointed at a .gd file: parse-only checking,
                       replaced by the `script_diagnostics` Fennara tool.
      "runtime"     — running the game or a scene: --path with no export flag, or --quit-after.
                       Replaced by the `runtime_session` + `runtime_script` Fennara tools.
      "import"      — `--import`, or a headless `--editor` run: importing assets. The open editor
                       imports new files itself; a second editor on the project is a real conflict.
      ""            — also for `--version` / `--help` alone: they run nothing.
      "other"       — Godot-invoking but none of the above matched (e.g. bare `godot`),
                       OR `invokes_godot_binary` found Godot somewhere in the text but
                       `_godot_invocation_segment` could not pin it to one statement — fail
                       CLOSED (a plain refusal) rather than guess "export" from a scan already
                       judged untrustworthy for that call.

    Export is checked FIRST: a real export invocation legitimately also carries `--path` (Godot's
    export needs the project path too), so without this order it would be misclassified as
    "runtime" instead of the one case a caller must let through.

    All flag tests below run against the TOKENS of the located segment only — never the raw
    command string — precisely because this function's answer controls ALLOW vs REFUSE, not just
    detected vs not. `_shell_command_words` (via `shlex`) also strips shell comments and dequotes
    strings before these tokens ever exist, so `--quit-after  # export via --export-release` or
    `echo "--export-release" && godot --quit-after ...` tokenize with no `--export-release` token
    anywhere near the actual Godot segment — see the regression tests for both shapes.
    """
    # Opening the editor through macOS rather than the binary: `open -a Godot`, `open Godot.app`.
    # It invokes no Godot binary this predicate would see, and it is exactly what a run did — and got
    # the Project Manager instead of the project.
    if opens_godot_app(cmd):
        return "editor"
    if not invokes_godot_binary(cmd):
        return ""
    seg = _godot_invocation_segment(cmd)
    if seg is None:
        return "other"
    low_tokens = [t.lower() for t in seg]
    # `godot --version` / `--help` opens no project, imports nothing and competes with nothing: 9
    # refusals in the 26/9 review, mostly verifiers probing the toolchain, each a wasted call.
    if len(seg) > 1 and all(t in ("--version", "--help", "-h") for t in low_tokens[1:]):
        return ""
    if any(flag in low_tokens for flag in _GODOT_EXPORT_FLAGS):
        return "export"
    if any(flag in low_tokens for flag in _GODOT_CHECK_FLAGS):
        return "diagnostics"
    for i, word in enumerate(seg[:-1]):
        if word in _GODOT_SCRIPT_FLAGS and seg[i + 1].lower().endswith(".gd"):
            return "diagnostics"
    if "--import" in low_tokens or (("--editor" in low_tokens or "-e" in low_tokens)
                                     and ("--headless" in low_tokens or "--quit-after" in low_tokens)):
        return "import"               # a headless editor run to import assets: its own advice
    if "--editor" in low_tokens or "-e" in low_tokens:
        return "editor"
    if "--path" in low_tokens or "--quit-after" in low_tokens:
        return "runtime"
    return "other"


def project_has_cpp(base_dir: str) -> bool:
    """True if the project already has a C++ module (a *.Build.cs under Source/). Failure-safe."""
    try:
        src = os.path.join(base_dir or "", "Source")
        for _root, _dirs, files in os.walk(src):
            if any(f.endswith(".Build.cs") for f in files):
                return True
    except Exception:
        pass
    return False


def cpp_allowed_for(engine: str, technology_value: str, has_cpp: bool):
    """Tri-state C++ permission. None = not Unreal (no guard); True = allowed; False = blocked.

    Allowed when the project is already C++ or the scoped technology permits C++/both;
    blocked for a Blueprint-scoped or unclear Blueprint-only Unreal project.
    """
    if engine != "unreal":
        return None
    if has_cpp:
        return True
    if _scope_permits_cpp(technology_value):
        return True
    return False


def read_scope_technology(project_root: str, session_id: str) -> str:
    """Best-effort read of the recorded 'technology' scope value under a project root. '' on any miss."""
    try:
        from glyph.knowledge.blueprint import BlueprintStore
        sc = BlueprintStore(project_root).get_scope(session_id)
        entry = (sc or {}).get("technology")
        if isinstance(entry, dict):
            return entry.get("value", "") or ""
    except Exception:
        pass
    return ""
