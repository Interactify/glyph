"""A check the planner wrote can be wrong in a way that fails on every tree.

Observed: task m2-01 wrote a correct 174-country GeoJSON and a 174-row nation roster, and blocked
after three attempts. Its second check did `require('./src/data/geo/countries.geojson')`; Node
compiles an unknown extension as JavaScript, so the check died before it tested anything. Worse, the
SyntaxError never reached Glyph: Node prints the source line first — for a one-line data file, the
whole 464 KB file — and exits, and a pipe keeps only its buffer (8 KB under uvloop). The project lead
then told the person the script had echoed geometry instead of writing files. It had written both.

The first fix read the failure's output for signs; an adversarial review confirmed 27 ways that
named the WORK's failures the check's fault. So every classification here is decided by the check's
own command text, and these tests run node and python for real — replayed text cannot notice a Node
version that prints a different stack.
"""
import asyncio
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import pytest_asyncio

from glyph.agent import accept_runner as ar
from glyph.knowledge.blueprint import TaskNode, _has_passing_verdict
from glyph.tools.captured import run_shell_captured

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
PY = shlex.quote(sys.executable)
GEO = {"type": "FeatureCollection", "features": [{"type": "Feature", "id": i, "properties": {"name": f"n{i}"},
       "geometry": {"type": "Polygon", "coordinates": [[[i * 0.1234567, -i * 0.7654321]] * 400]}}
       for i in range(174)]}


def _project(tmp: Path) -> Path:
    (tmp / "src/data").mkdir(parents=True)
    (tmp / "src/data/countries.geojson").write_text(json.dumps(GEO))                    # one line, ~2.5 MB
    (tmp / "src/data/small.geojson").write_text('{"type":"FeatureCollection","features":[]}')
    (tmp / "src/data/truncated.geojson").write_text(json.dumps(GEO)[:5000])
    (tmp / "src/data/nations.csv").write_text("name,count\nDenmark,5\n")
    (tmp / "src/data/bad.json").write_text('{"a": 1,}')
    (tmp / "src/broken.js").write_text("module.exports = {a: 1,,}\n")
    (tmp / "src/undefined.js").write_text("module.exports.bar = () => foo + 1\n")
    (tmp / "src/load.js").write_text("module.exports = () => require('./data/small.geojson')\n")
    (tmp / "src/parse.js").write_text("module.exports = p => JSON.parse(require('fs').readFileSync(p, 'utf8'))\n")
    (tmp / "game.js").write_text("let x = ;\n")
    (tmp / "badmod.py").write_text("def f(:\n    pass\n")
    (tmp / "namemod.py").write_text("def f():\n    return missing_name\n")
    (tmp / "src/Code.gs").write_text("function onOpen() {\n  const rows = [1, 2, 3;\n}\n")
    (tmp / "src/Undefined.gs").write_text("buildConfig()\n")
    (tmp / "src/mod.es6").write_text("export const a = ;\n")
    (tmp / "src/data/countries.dat").write_text(json.dumps(GEO["features"][0]))
    (tmp / "src/data/nan.geojson").write_text('{"type":"FeatureCollection","features":[],"bbox":[NaN]}')
    (tmp / "src/data/rows.json").write_text("[1, 2, 3]")
    (tmp / "src/patterns.json").write_text('{"year": "([0-9]{4}"}')
    (tmp / "hooks").mkdir()
    (tmp / "hooks/geojson.js").write_text("require.extensions['.geo.json'] = require.extensions['.json']\n")
    return tmp


async def _classify(tmp: Path, cmd: str) -> tuple[int, str, str]:
    cmd = cmd.strip()
    code, out = await run_shell_captured(cmd, cwd=str(tmp))
    return code, out, (await asyncio.to_thread(ar.broken_check, code, out, cmd))


BROKEN = {
    "require of a one-line 2.5 MB geojson": """node -e "const g = require('./src/data/countries.geojson'); console.log(g.features.length)" """,
    "require of a small geojson": """node -e "require('./src/data/small.geojson')" """,
    "require of a csv": """node -e "require('./src/data/nations.csv')" """,
    "inline node script that does not parse": """node -e "const a = ;" """,
    "inline ES module script that does not parse": """node --input-type=module -e "import fs from 'fs'; const a = ;" """,
    "output from an earlier step before it": """echo building the data && node -e "const a = ;" """,
    "inline python that does not parse": f"""{PY} -c "print(1" """,
    "a command line the shell cannot parse": """node -e 'console.log("the nation's count")'""",
    "the m2-01 require written with escaped quotes": """node -e "const g = require(\\"./src/data/countries.geojson\\"); console.log(g.features.length)" """,
    "valid JSON saved under an unknown extension": """node -e "require('./src/data/countries.dat')" """,
    "a check reached through cd": """cd src && node -e "require('./data/small.geojson')" """,
}

REAL = {
    "a syntax error in the project's own .js": """node -e "require('./src/broken.js')" """,
    "an undefined name in the project's own .js": """node -e "require('./src/undefined.js').bar()" """,
    "a .json the work wrote that does not parse": """node -e "require('./src/data/bad.json')" """,
    "JSON.parse of a file the work wrote": """node -e "JSON.parse(require('fs').readFileSync('src/data/truncated.geojson','utf8'))" """,
    "the project's own loader parsing a broken file": """node -e "require('./src/parse.js')('src/data/bad.json')" """,
    "eval of the project's broken script": """node -e "eval(require('fs').readFileSync('game.js','utf8'))" """,
    "require of a geojson the work truncated": """node -e "require('./src/data/truncated.geojson')" """,
    "the project's own module requiring a data file": """node -e "require('./src/load.js')()" """,
    "the project's module failing on the data file the check also names":
        """node -e "require('./src/load.js')(); require('./src/data/small.geojson')" """,
    "a missing file": """node -e "require('./src/data/missing.geojson')" """,
    "data of the wrong shape": """node -e "const g = {}; console.log(g.features.length)" """,
    "an assertion that says FAIL": """node -e "console.error('FAIL roster', 3); process.exit(1)" """,
    "an inline name the work may have been meant to define": """node -e "console.log(nations.length)" """,
    "a python module the work wrote that does not parse": f"""{PY} -c "import badmod" """,
    "a python name error inside the project's module": f"""{PY} -c "import namemod; namemod.f()" """,
    "an inline python name the work may have been meant to export": f"""{PY} -c "print(undefined_name)" """,
    "a program the task may have been meant to install": "glyph-no-such-tool --version",
    "an Apps Script file the work broke": """node -e "require('./src/Code.gs')" """,
    "an Apps Script file calling what the work never defined": """node -e "require('./src/Undefined.gs')" """,
    "an .es6 module the work broke": """node -e "require('./src/mod.es6')" """,
    "a geojson with NaN, which JSON.parse rejects": """node -e "require('./src/data/nan.geojson')" """,
    "the work's hook registering the wrong extension": """node -e "require('./hooks/geojson'); require('./src/data/small.geojson')" """,
    "a hook loaded through NODE_OPTIONS": """NODE_OPTIONS='--require ./hooks/geojson.js' node -e "require('./src/data/small.geojson')" """,
    "a fallback that only runs when the work failed": """node -e "process.exit(require('./src/data/rows.json').length === 174 ? 0 : 1)" || node -e "console.error('expected 174'; process.exit(1)" """,
    "a later line that only runs when the work failed": "node -e \"process.exit(require('./src/data/rows.json').length === 174 ? 0 : 1)\" && exit 0\necho 'the roster doesn't have 174 rows' >&2\nexit 1",
}


@needs_node
@pytest.mark.parametrize("case", sorted(BROKEN))
async def test_a_check_that_fails_on_its_own_is_named_broken(tmp_path, case):
    code, out, why = await _classify(_project(tmp_path), BROKEN[case])
    assert code != 0 and why, f"{case}: exit {code}\n{out[-600:]}"


@needs_node
@pytest.mark.parametrize("case", sorted(REAL))
async def test_a_failure_of_the_work_stays_a_failure(tmp_path, case):
    code, out, why = await _classify(_project(tmp_path), REAL[case])
    assert code != 0, f"{case} should fail: {out[-400:]}"
    assert why == "", f"{case} was named broken: {why}"


@needs_node
async def test_a_regex_the_work_wrote_that_throws_inside_a_typescript_check_is_the_works(tmp_path):
    """`node -e` strips TypeScript on newer Node; `node --check` does not. A SyntaxError thrown while
    the script RAN (new RegExp on the work's pattern) is not the script failing to compile."""
    probe = subprocess.run(["node", "-e", "const x: number = 1"], capture_output=True)
    if probe.returncode != 0:
        pytest.skip("this node does not strip TypeScript from -e")
    code, out, why = await _classify(_project(tmp_path),
        """node -e "const p: Record<string, string> = require('./src/patterns.json'); for (const k in p) new RegExp(p[k])" """)
    assert code != 0 and "Invalid regular expression" in out and why == ""


@needs_node
async def test_the_geojson_reason_names_the_file_and_the_cause(tmp_path):
    _c, _o, why = await _classify(_project(tmp_path), BROKEN["require of a one-line 2.5 MB geojson"])
    assert "countries.geojson" in why and "require()" in why and "SyntaxError" in why


@needs_node
async def test_a_script_its_own_npm_script_runs_is_the_projects_not_the_checks(tmp_path):
    """`npm run chk` whose script is an inline node that does not parse prints the same `[eval]`
    SyntaxError — but the check's own line holds no script, so nothing of it was the check's."""
    if shutil.which("npm") is None:
        pytest.skip("npm is not installed")
    tmp = _project(tmp_path)
    (tmp / "package.json").write_text(json.dumps({"name": "p", "scripts": {"chk": "node -e \"const a = ;\""}}))
    code, out, why = await _classify(tmp, "npm run chk")
    assert code != 0 and "SyntaxError" in out and why == ""


@needs_node
@pytest.mark.parametrize("loop", ["asyncio", "uvloop"])
def test_the_error_behind_a_long_line_reaches_the_check(tmp_path, loop):
    """The measured cause: through a pipe the default loop kept 65,536 bytes and uvloop 8,192, and
    the SyntaxError after the source line was simply gone."""
    tmp = _project(tmp_path)
    cmd = BROKEN["require of a one-line 2.5 MB geojson"]

    async def main():
        return await run_shell_captured(cmd, cwd=str(tmp))
    if loop == "uvloop":
        uvloop = pytest.importorskip("uvloop")
        code, out = uvloop.run(main())
    else:
        code, out = asyncio.run(main())
    assert "SyntaxError" in out and len(out) > 1_000_000
    shaped = ar.shape_output(out)
    assert "SyntaxError" in shaped and "countries.geojson:1" in shaped.splitlines()[0]
    assert max(len(ln) for ln in shaped.splitlines()) < 300


@needs_node
@pytest.mark.parametrize("loop", ["asyncio", "uvloop"])
def test_the_shell_tool_shows_the_error_behind_a_long_line(tmp_path, loop):
    """The agent's own shell had both faults: the pipe dropped the error, and the cut kept the first
    8,192 characters — coordinates."""
    from glyph.tools.shell import ShellTool, ShellArgs
    tmp = _project(tmp_path)
    tool = ShellTool()

    async def main():
        return await tool.run(ShellArgs(command=BROKEN["require of a one-line 2.5 MB geojson"], workdir=str(tmp)))
    if loop == "uvloop":
        uvloop = pytest.importorskip("uvloop")
        res = uvloop.run(main())
    else:
        res = asyncio.run(main())
    assert res["truncated"] is True
    assert "SyntaxError: Unexpected token" in res["stderr"]
    assert "countries.geojson:1" in res["stderr"]
    assert len(res["stderr"]) < 12_000


def test_short_output_is_kept_as_it_is():
    assert ar.shape_output("OK 174 nations 174 features") == "OK 174 nations 174 features"


def test_output_that_fits_is_not_cut_at_all():
    """A 495-character failure line is the whole message; cutting it at 240 loses the part that says
    what failed. Lines are only capped when the output does not fit."""
    line = "AssertionError: expected " + "x" * 470
    assert ar.shape_output(line) == line
    from glyph.tools.shell import _truncate
    body = json.dumps({"k": "v" * 2400})
    assert _truncate(body) == (body, False)


def test_a_reader_gets_its_limit_and_the_last_lines_even_with_an_error_in_between():
    from glyph.tools.shell import MAX_OUTPUT, _truncate
    noisy = "\n".join(["a" * 1900] * 20 + ["Error: the first thing broke"] + ["b" * 1900] * 20 + ["done: 3 of 4"])
    shaped, cut = _truncate(noisy)
    assert cut and len(shaped) <= MAX_OUTPUT + 200
    assert shaped.rstrip().endswith("done: 3 of 4")
    assert "Error: the first thing broke" in shaped


async def _run(checks, results_by_cmd):
    async def run_command(cmd):
        return results_by_cmd[cmd]

    async def http_get(url):
        return 200
    return await ar.run_checks(checks, "/tmp", run_command=run_command, http_get=http_get)


@needs_node
async def test_a_broken_check_neither_blocks_nor_vouches(tmp_path):
    tmp = _project(tmp_path)
    cmd = BROKEN["require of a small geojson"].strip()
    code, out = await run_shell_captured(cmd, cwd=str(tmp))
    res = await _run([{"type": "command", "cmd": "npm run build:geo", "name": "build"},
                      {"type": "command", "cmd": cmd, "name": "roster"}],
                     {"npm run build:geo": (0, "[geo] wrote 174 features"), cmd: (code, out)})
    build, roster = res["results"]
    assert build["passed"] is True
    assert roster["passed"] is None and roster["broken"] and roster["command"] == cmd
    text = ar.format_results(res)
    assert "⚠ roster could not run" in text and "✗" not in text


@needs_node
async def test_a_real_failure_is_still_false(tmp_path):
    tmp = _project(tmp_path)
    cmd = REAL["a .json the work wrote that does not parse"].strip()
    code, out = await run_shell_captured(cmd, cwd=str(tmp))
    res = await _run([{"type": "command", "cmd": cmd, "name": "load"}], {cmd: (code, out)})
    assert res["results"][0]["passed"] is False and "broken" not in res["results"][0]
    assert "SyntaxError" in res["results"][0]["output"]


def test_the_verifier_is_told_why_first_with_the_command_capped():
    long_cmd = "node -e \"" + "x" * 600 + "\""
    broken = [{"name": "roster", "command": long_cmd, "broken": "the check loads `countries.geojson` with require()"}]
    text = ar.acceptance_with_broken_checks("writes 174 nations", broken)
    assert text.startswith("writes 174 nations")
    assert ar.BROKEN_CHECKS_HEADER in text and "Judge the acceptance directly" in text
    assert "- the check loads `countries.geojson`" in text and len(text) < 600
    assert ar.acceptance_with_broken_checks("writes 174 nations", []) == "writes 174 nations"


def test_an_interrupted_task_with_a_broken_check_is_not_promoted_to_done():
    """After a restart, an in_progress leaf whose recorded checks pass is promoted to done without
    re-running. With a broken check the verdict was the verifier's, and it was never recorded."""
    node = TaskNode(id="a", title="A", check_results=[
        {"type": "command", "name": "build", "passed": True, "output": ""},
        {"type": "command", "name": "roster", "passed": None, "output": "", "broken": "x"}])
    assert ar.accept_verdict(node.check_results)[0] is True      # the machine part alone would pass
    assert _has_passing_verdict(node) is False


def test_an_interrupted_task_whose_checks_were_all_skipped_is_not_promoted_either():
    node = TaskNode(id="a", title="A", check_results=[
        {"type": "command", "name": "npm test", "passed": None, "output": "(skipped: no baseline)"}])
    assert _has_passing_verdict(node) is False


# ---------------------------------------------------------------------------------------------------
# Through the real engine: execute_plan → verify_leaf / the rescue, not a copy of their logic.
# ---------------------------------------------------------------------------------------------------
from glyph.agent.engine import Engine
from glyph.agent.llm import AssistantTurn
from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database

INLINE_BROKEN = f'{PY} -c "print(1"'          # the check's own script does not compile
REAL_FAIL = f"""{PY} -c "import sys; print('FAIL roster 3'); sys.exit(1)" """


class _LLM:
    def __init__(self, content, raise_exc=False):
        self.content, self.raise_exc = content, raise_exc

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        if self.raise_exc:
            raise ConnectionError("Connection refused")
        return AssistantTurn(content=self.content, tool_calls=[])


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


def _git(work: Path, *args):
    subprocess.run(["git", *args], cwd=work, check=True, capture_output=True)


async def _execute(db, tmp_path, monkeypatch, checks, verdict, report="Wrote both files; 174 nations.",
                   acceptance="writes nations.auto.json with 174 rows", components=None, prepare=None,
                   model_down=False, verify=True):
    from glyph.builtin.tools import DelegateTool
    from glyph.tools.base import ToolRegistry
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    work = tmp_path / "work"
    work.mkdir()
    if prepare:
        prepare(work)
    await db.set_session_working_dir("s1", str(work))     # a real folder: the blocked path's rescue runs
    store = BlueprintStore(resolve_blueprint_base(str(work), str(tmp_path / "p")))
    store.write_node("s1", TaskNode(id="root", title="root", children=["a"]))
    store.write_node("s1", TaskNode(id="a", title="Extract nations", parent="root", acceptance=acceptance,
                                    checks=checks, components=list(components or [])))
    calls, broadcasts = [], []

    async def verifier(history, *, task="", acceptance="", **_):
        calls.append(acceptance)
        return verdict

    engine = Engine(db=db, llm_factory=lambda model=None: _LLM(report, raise_exc=model_down),
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
                    store_factory=lambda pid: KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p")),
                    broadcast=broadcasts.append, reflect_enabled=lambda: False,
                    verify_enabled=lambda: verify, approvals=None)
    monkeypatch.setattr(engine, "_make_verifier", lambda *a, **k: verifier)
    engine.start()
    await engine.enqueue("s1", "p1", "Execute the plan.", run_mode="execute_plan")
    await engine.resume()
    # Real git and npm runs (with a baseline each) take longer than a default wait allows.
    await engine.queue_idle(timeout=120)
    return store.get_node("s1", "a"), calls, json.dumps(broadcasts, ensure_ascii=False)


async def test_the_other_checks_pass_and_the_verifier_judges_what_the_broken_one_was_for(db, tmp_path, monkeypatch):
    node, calls, said = await _execute(db, tmp_path, monkeypatch,
                                       [{"type": "command", "cmd": "true", "name": "build"},
                                        {"type": "command", "cmd": INLINE_BROKEN, "name": "roster"}],
                                       (True, "both files are there"))
    assert node.status == "done"
    assert calls and ar.BROKEN_CHECKS_HEADER in calls[0] and "writes nations.auto.json" in calls[0]
    assert "could not run" in said and "not counted against the task" in said


async def test_the_verifier_can_still_say_no(db, tmp_path, monkeypatch):
    node, calls, _ = await _execute(db, tmp_path, monkeypatch,
                                    [{"type": "command", "cmd": "true", "name": "build"},
                                     {"type": "command", "cmd": INLINE_BROKEN, "name": "roster"}],
                                    (False, "nations.auto.json is missing"))
    assert calls and node.status != "done"


async def test_a_broken_check_alone_falls_to_the_verifier_with_the_reason(db, tmp_path, monkeypatch):
    node, calls, _ = await _execute(db, tmp_path, monkeypatch,
                                    [{"type": "command", "cmd": INLINE_BROKEN, "name": "roster"}],
                                    (True, "ok"))
    assert node.status == "done"
    assert calls and ar.BROKEN_CHECKS_HEADER in calls[0]


async def test_a_real_failure_beside_a_broken_check_blocks_without_asking_a_model(db, tmp_path, monkeypatch):
    node, calls, _ = await _execute(db, tmp_path, monkeypatch,
                                    [{"type": "command", "cmd": REAL_FAIL, "name": "build"},
                                     {"type": "command", "cmd": INLINE_BROKEN, "name": "roster"}],
                                    (True, "ok"))
    assert node.status != "done"
    assert calls == []


async def test_with_no_verifier_a_broken_check_blocks_instead_of_passing(db, tmp_path, monkeypatch):
    """Whether a check is broken is a judgement about the check. Being wrong must cost a verification,
    never a false done — so with nobody to verify, it blocks."""
    for checks in ([{"type": "command", "cmd": "true", "name": "build"},
                    {"type": "command", "cmd": INLINE_BROKEN, "name": "roster"}],
                   [{"type": "command", "cmd": INLINE_BROKEN, "name": "roster"}]):
        sub = tmp_path / f"v{len(checks)}"
        sub.mkdir()
        d = await Database.connect(str(sub / "t.db"))
        try:
            node, calls, _ = await _execute(d, sub, monkeypatch, checks, (True, "ok"), verify=False)
        finally:
            await d.close()
        assert node.status == "blocked", checks


async def test_the_rescue_does_not_run_when_no_model_ever_answered(db, tmp_path, monkeypatch):
    """Model server down: the check passes because it passed before the task too. Nothing ran."""
    node, _calls, said = await _execute(db, tmp_path, monkeypatch,
                                        [{"type": "command", "cmd": "true", "name": "build"}],
                                        (True, "ok"), model_down=True)
    assert node.status == "blocked"
    assert "was about to be blocked" not in said


async def test_the_rescue_does_not_overrule_a_check_that_already_said_no(db, tmp_path, monkeypatch):
    """A flaky or state-dependent check fails every verification, then passes once more on the path to
    blocked. The machine verdict already stood; one green run must not overrule it."""
    flaky = "n=$(cat .n 2>/dev/null || echo 0); n=$((n+1)); echo $n > .n; test $n -ge 4"
    node, _calls, said = await _execute(db, tmp_path, monkeypatch,
                                        [{"type": "command", "cmd": flaky, "name": "suite"}], (True, "ok"))
    assert node.status == "blocked"
    assert "was about to be blocked" not in said


async def test_the_rescue_before_blocking_actually_runs(db, tmp_path, monkeypatch):
    """A run that ends without a report is opinion about the work; a passing acceptance command is a
    fact. The rescue on the blocked path was wired, but `_ar` was only ever imported inside
    verify_leaf — so in the engine it raised NameError, the executor swallowed it as "not proved",
    and it never rescued anything."""
    node, _calls, said = await _execute(db, tmp_path, monkeypatch,
                                        [{"type": "command", "cmd": "true", "name": "build"}],
                                        (False, "I could not tell"), report="")
    assert node.status == "done"
    assert "was about to be blocked" in said


async def test_the_rescue_does_not_count_a_check_that_could_not_run(db, tmp_path, monkeypatch):
    node, _calls, said = await _execute(db, tmp_path, monkeypatch,
                                        [{"type": "command", "cmd": "true", "name": "build"},
                                         {"type": "command", "cmd": INLINE_BROKEN, "name": "roster"}],
                                        (True, "ok"), report="")
    assert node.status == "blocked"
    assert "was about to be blocked" not in said


async def test_the_rescue_does_not_mark_a_run_that_did_nothing_done_on_a_file_that_was_already_there(
        db, tmp_path, monkeypatch):
    """No checks, and an acceptance naming a file that existed before the task began. A guessed
    `file_exists` passes on it whether or not anything was done."""
    def prepare(work):
        (work / "src").mkdir()
        (work / "src/main.py").write_text("raise SystemExit('crash')\n")
    node, _calls, said = await _execute(db, tmp_path, monkeypatch, [], (True, "ok"), report="",
                                        acceptance="src/main.py no longer exits with 'crash' when started",
                                        prepare=prepare)
    assert node.status == "blocked"
    assert "was about to be blocked" not in said


async def test_a_model_that_never_answered_is_not_judged_like_a_report(db, tmp_path, monkeypatch):
    """Server down: every sub-agent's only words are "The model could not respond: …". That was
    judged as a report, and a guessed path in the acceptance marked the leaf done with no model run."""
    def prepare(work):
        (work / "src").mkdir()
        (work / "src/config.ts").write_text("export const retries = 1\n")
    node, calls, _ = await _execute(db, tmp_path, monkeypatch, [], (True, "ok"),
                                    acceptance="src/config.ts exports retries = 3",
                                    prepare=prepare, model_down=True)
    assert node.status == "blocked"
    assert calls == []


async def test_the_rescue_does_not_overrule_a_component_boundary(db, tmp_path, monkeypatch):
    def prepare(work):
        _git(work, "init", "-q")
        _git(work, "config", "user.email", "t@t")
        _git(work, "config", "user.name", "t")
        (work / "api").mkdir()
        (work / "web/src").mkdir(parents=True)
        (work / "api/server.py").write_text("x = 1\n")
        (work / "web/src/App.tsx").write_text("export {}\n")
        (work / "docs/components").mkdir(parents=True)
        (work / "docs/components/manifest.json").write_text(json.dumps({"version": 1, "components": [
            {"id": "api", "name": "API", "paths": ["api"]}, {"id": "web", "name": "Web", "paths": ["web"]}]}))
        _git(work, "add", "-A")
        _git(work, "commit", "-qm", "init")
        (work / "web/src/App.tsx").write_text("export const crossed = true\n")   # another component's file
    node, _calls, said = await _execute(db, tmp_path, monkeypatch,
                                        [{"type": "command", "cmd": "true", "name": "build"}],
                                        (True, "ok"), components=["api"], prepare=prepare)
    assert node.status == "blocked"
    assert "was about to be blocked" not in said


async def test_the_rescue_does_not_overrule_a_regression_and_keeps_its_record(db, tmp_path, monkeypatch):
    if shutil.which("npm") is None:
        pytest.skip("npm is not installed")

    def prepare(work):
        _git(work, "init", "-q")
        _git(work, "config", "user.email", "t@t")
        _git(work, "config", "user.name", "t")
        (work / "package.json").write_text(json.dumps({"name": "p", "scripts": {
            "test": "node -e \"process.exit(require('fs').readFileSync('flag.txt','utf8').trim()==='ok'?0:1)\""}}))
        (work / "flag.txt").write_text("ok\n")
        _git(work, "add", "-A")
        _git(work, "commit", "-qm", "init")
        (work / "flag.txt").write_text("broken\n")        # the task's tree breaks a suite that passed
    node, _calls, said = await _execute(db, tmp_path, monkeypatch,
                                        [{"type": "command", "cmd": "true", "name": "build"}],
                                        (True, "ok"), prepare=prepare)
    assert node.status == "blocked"
    assert "was about to be blocked" not in said
    assert any("REGRESSION" in (r.get("output") or "") for r in node.check_results)


async def test_the_verifier_reads_the_reason_even_after_a_long_acceptance(db, tmp_path):
    """m2-01's acceptance is 422 characters and its check command 590: under one 1,000-char cap the
    reason was cut off, and a verifier re-running the same require() would reject correct work."""
    from glyph.builtin.tools import DelegateTool
    from glyph.tools.base import ToolRegistry
    seen = []

    class Judge:
        async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
            seen.append("\n".join(str(m.get("content", "")) for m in messages))
            return AssistantTurn(content="APPROVED\nok", tool_calls=[])

    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    engine = Engine(db=db, llm_factory=lambda model=None: Judge(),
                    registry_factory=lambda store=None, disabled=None: ToolRegistry([DelegateTool()]),
                    store_factory=lambda pid: store, broadcast=lambda d: None)
    verifier = engine._make_verifier(project_id="p1", session_id="s1", store=store, main_model="m",
                                     disabled_tools=set(), limit=8192, sub_cap=3, emit=lambda e: None)
    acceptance = "A" * 990
    reason = "the check loads `countries.geojson` with require(), which compiles it as JavaScript"
    await verifier([], task="t", acceptance=ar.acceptance_with_broken_checks(
        acceptance, [{"name": "roster", "command": "node -e \"" + "x" * 590 + "\"", "broken": reason}]))
    assert seen and reason in seen[0] and "A" * 990 in seen[0]


@needs_node
async def test_the_real_m2_01_shape_through_the_engine(db, tmp_path, monkeypatch):
    """The whole incident, end to end: a correct one-line geojson, a build check that passes, and a
    check that require()s the geojson. Through the engine's own runner the SyntaxError used to be cut
    off by the pipe, the check read as a real failure, and the task blocked with no model asked."""
    node, calls, said = await _execute(
        db, tmp_path, monkeypatch,
        [{"type": "command", "cmd": "true", "name": "build"},
         {"type": "command", "name": "roster",
          "cmd": "node -e \"const g=require('./src/data/countries.geojson'); if(g.features.length<170)process.exit(1)\""}],
        (True, "174 features, 174 nations"), prepare=_project)
    roster = next(r for r in node.check_results if r["name"] == "roster")
    assert roster["passed"] is None and "countries.geojson" in roster["broken"]
    assert "SyntaxError" in roster["output"]
    assert calls and node.status == "done"


async def test_the_rescue_does_not_take_a_planner_written_file_check_as_proof_of_work(db, tmp_path, monkeypatch):
    """A `file_exists` the planner wrote passes on a file that was there before the task, too."""
    def prepare(work):
        (work / "src").mkdir()
        (work / "src/main.py").write_text("raise SystemExit('crash')\n")
    node, _calls, said = await _execute(db, tmp_path, monkeypatch,
                                        [{"type": "file_exists", "path": "src/main.py", "name": "main"}],
                                        (True, "ok"), report="", prepare=prepare)
    assert node.status == "blocked"
    assert "was about to be blocked" not in said


@needs_node
async def test_a_hook_in_the_servers_own_node_options_makes_it_the_works(tmp_path, monkeypatch):
    tmp = _project(tmp_path)
    monkeypatch.setenv("NODE_OPTIONS", f"--require {tmp / 'hooks/geojson.js'}")
    code, out, why = await _classify(tmp, """node -e "require('./src/data/small.geojson')" """)
    assert code != 0 and why == ""


def test_a_step_that_could_change_the_interpreter_leaves_the_script_unjudged():
    for step in ("nvm use 18", "uv run true", ". venv/bin/activate", "source env.sh", "env A=1",
                 "export A=1", "npx tsx", "docker compose exec app true"):
        assert ar._inline_scripts(f'{step} && node -e "const a = ;"') == [], step
    assert ar._inline_scripts('npm run build && node -e "const a = ;"') == [("node", "const a = ;", False)]
    assert ar._inline_scripts('node -e "x" || node -e "const a = ;"') == []
