"""One benchmark run, and n of them: clone, ask, answer prompts by a fixed policy, wait, collect.

Each run gets its own scratch instance (fresh database, home and workspace) and fresh clones, so
nothing a run learns, remembers or writes reaches the next run's input. Runs are sequential: they
share model servers, and time and turns are part of the result.

A record never hides how it was made: it says how its answer was picked, which prompts were
answered and how, whether it timed out, and whether a source checkout was dirty.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import sqlite3
import subprocess
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from glyph.bench.definition import Benchmark
from glyph.bench.scratch import Scratch, ScratchSpec
from glyph.bench.source import SourceProject, connect_ro

#: A git remote URL no transport exists for: a push from a clone fails instead of reaching the
#: source's remote.
NO_PUSH_URL = "no-push://glyph-benchmark"
ACTIVE = ("queued", "running")
POLL_SECONDS = 5.0
#: How the answer is chosen, stated in every record.
ANSWER_PICK = ("the longest non-empty `assistant` or `thought` message of the MAIN run (no sub-agent's "
               "rows) after the task's user message (a verifier round can leave the answer as a "
               "thought)")
#: The only roles an answer is read from. UI-only rows (note, learned, lead, summary, behaviour …)
#: exist for rehydrating the screen and never qualify.
ANSWER_ROLES = ("assistant", "thought")
#: How long past `max_minutes` a scratch may live before it stops itself, whatever its runner does.
DEADLINE_MARGIN_S = 600
#: What each prompt type is answered with, and where. A benchmark changes nothing, so approvals
#: are refused; a password is never known; a failed verification stops; a blocked task is skipped.
POLICY: dict[str, tuple[str, dict | None]] = {
    "clarify_requested": ("/api/clarify/{id}", None),     # the benchmark's clarify_answer
    "approval_requested": ("/api/approvals/{id}", {"approved": False}),
    "password_requested": ("/api/passwords/{id}", {"password": ""}),
    "verify_escalation": ("/api/escalations/{id}", {"decision": "stop"}),
    "blocked_task": ("/api/blocked-tasks/{id}", {"action": "skip"}),
}
#: Role models named in a record's model summary (names only).
ROLE_KEYS = ("model", "utility_model", "execution_model", "decomposition_model",
             "verification_model", "escalation_model")


class WorkError(RuntimeError):
    """A part cannot be copied for a run."""


class _SetupFailed(Exception):
    """The benchmark's setup exited non-zero: the question is never asked."""


class RunError(RuntimeError):
    """A benchmark cannot be run as asked."""


@dataclass(frozen=True)
class Condition:
    name: str
    code: Path          # the checkout under test


@dataclass
class Setup:
    """What every run of a benchmark shares."""
    project: SourceProject | None
    model_rows: dict[str, str]
    python: Path
    port: int
    scratch_factory: Callable[[ScratchSpec], Scratch] = Scratch
    allow_docker: bool = False
    #: The runner's measured effort levels for the seeded servers (source.read_effort_calibration).
    effort_calibration: dict[str, dict] = field(default_factory=dict)


@dataclass
class PartCopy:
    name: str
    source_root: str
    dest: str
    source_commit: str
    source_dirty: bool
    kind: str = ""
    is_default: bool = False
    #: False for a project without parts: its root is copied and no part is made for it.
    registered: bool = True


@dataclass
class RunRecord:
    run_id: str
    benchmark: str
    condition: str
    index: int
    code_condition: str = ""          # the condition a calibration's A/A′ were made from
    session_id: str = ""
    project_id: str = ""
    work_root: str = ""
    work_root_real: str = ""
    scratch_root: str = ""
    started_at: str = ""
    status: str = ""
    timed_out: bool = False
    answer: str = ""
    answer_role: str = ""
    answer_pick: str = ANSWER_PICK
    answer_candidates: list = field(default_factory=list)
    answer_excluded_sub_agent_rows: int = 0
    prompts: list = field(default_factory=list)
    turns: int | None = None
    calls: int | None = None
    sub_agents: int | None = None
    duration_s: float = 0.0
    code_commit: str = ""
    code_dirty: bool | None = None
    model_summary: dict = field(default_factory=dict)
    parts: list = field(default_factory=list)
    effort: str = ""
    #: The measured effort entries the scratch started with (keys only); [] = it measured its own.
    effort_calibration: list = field(default_factory=list)
    compose_project: str = ""
    setup_result: dict = field(default_factory=dict)
    after_result: dict = field(default_factory=dict)


#: How much of a hook's output a record keeps (the end, where a score or an error is).
HOOK_TAIL = 4000


def run_hook(command: str, cwd: Path, env: dict[str, str], timeout_s: float = 900) -> dict:
    """Run a benchmark's `setup` or `after` command in `cwd` with the scratch's environment.
    Returns {"command", "exit", "tail"}. The exit is the shell's own: a background child it leaves
    holding the output open is not waited for, and is stopped with the hook's process group on
    every path. A shell still running at `timeout_s` is stopped the same way and reads
    `exit = -1`, with what it printed so far."""
    import tempfile
    from glyph import procgroup
    with tempfile.TemporaryFile() as out:
        proc = subprocess.Popen(["/bin/sh", "-c", command], cwd=str(cwd), env=env,
                                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                start_new_session=True)
        try:
            code = proc.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            code = -1
        finally:
            procgroup.reap_group(proc.pid)
            proc.wait()
        out.seek(0)
        text = out.read().decode("utf-8", "replace")
    return {"command": command, "exit": code, "tail": text[-HOOK_TAIL:]}


#: What the scratch child removes from its own environment at boot (the key, and what names the
#: condition): a hook runs code from the clone, so it must never see them either.
RUNNER_ONLY_ENV = ("GLYPH_API_KEYS", "GLYPH_BENCH_CODE", "GLYPH_BENCH_PARENT",
                   "GLYPH_BENCH_DEADLINE", "PYTHONPATH")


def _guarded_hook(command: str, cwd: Path, env: dict[str, str]) -> dict:
    """run_hook, with a hook that cannot even start recorded instead of raised: an `after` runs in
    a `finally`, and an exception there would replace the run's own and lose its record."""
    try:
        return run_hook(command, cwd, env)
    except Exception as exc:
        return {"command": command, "exit": None, "tail": "", "error": f"{type(exc).__name__}: {exc}"}


# ---- git -----------------------------------------------------------------------------------------

def _git(cwd, *args, check=True) -> subprocess.CompletedProcess:
    # --no-optional-locks: `git status` would otherwise refresh the index — a write, under
    # index.lock, into a source checkout the runner promises only to read.
    r = subprocess.run(["git", "--no-optional-locks", "-C", str(cwd), *args], capture_output=True,
                       text=True, stdin=subprocess.DEVNULL)
    if check and r.returncode != 0:
        raise WorkError(f"git {' '.join(args)} in {cwd} failed: {r.stderr.strip()}")
    return r


def _is_repo(path: Path) -> bool:
    r = _git(path, "rev-parse", "--show-toplevel", check=False)
    return r.returncode == 0 and Path(r.stdout.strip()).resolve() == path.resolve()


def commit_state(path: Path) -> tuple[str, bool | None]:
    """(HEAD, dirty) of a checkout; ("", None) when it is not one."""
    head = _git(path, "rev-parse", "HEAD", check=False)
    if head.returncode != 0:
        return "", None
    status = _git(path, "status", "--porcelain", check=False)
    return head.stdout.strip(), bool(status.stdout.strip())


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.") or "part"


def prepare_work(project: SourceProject, work_root: Path) -> list[PartCopy]:
    """Clone every part of `project` under `work_root`, keeping each part's place relative to the
    project root (or its name when it lives elsewhere). A project without parts has its root cloned
    as `work_root` itself. Only `git clone` touches a source, and it only reads. Each clone keeps the
    source's own origin URL (so the model sees the same repository) with a push URL that goes
    nowhere."""
    work_root = Path(work_root)
    if work_root.exists() and any(work_root.iterdir()):
        raise WorkError(f"{work_root} is not empty")
    parts = list(project.parts)
    implicit = not parts
    if implicit:
        if not project.root_dir:
            raise WorkError(f"project {project.name!r} has neither parts nor a root directory")
        from glyph.bench.source import SourcePart
        parts = [SourcePart(name=project.name, root_dir=project.root_dir, is_default=True)]
    root = Path(project.root_dir).resolve() if project.root_dir else None
    copies: list[PartCopy] = []
    taken: set[Path] = set()
    for part in parts:
        src = Path(part.root_dir).expanduser()
        if not src.is_dir():
            raise WorkError(f"part {part.name!r}: no directory at {src}")
        if not _is_repo(src):
            raise WorkError(f"part {part.name!r} at {src} is not a git repository "
                            "(each run works on a fresh `git clone` of it)")
        src = src.resolve()
        if implicit:
            dest = work_root
        elif root is not None and src != root and root in src.parents:
            dest = work_root / src.relative_to(root)
        else:
            dest = work_root / _safe(part.name)
        if dest in taken:
            raise WorkError(f"two parts would be copied to {dest}")
        taken.add(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        commit, dirty = commit_state(src)
        r = subprocess.run(["git", "clone", "--quiet", "--no-hardlinks", str(src), str(dest)],
                           capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if r.returncode != 0:
            raise WorkError(f"git clone of part {part.name!r} failed: {r.stderr.strip()}")
        origin = _git(src, "remote", "get-url", "origin", check=False)
        if origin.returncode == 0 and origin.stdout.strip():
            _git(dest, "remote", "set-url", "origin", origin.stdout.strip())
            _git(dest, "config", "remote.origin.pushurl", NO_PUSH_URL)
        else:
            # The clone's origin is the source checkout itself; with none, a push has nowhere to go.
            _git(dest, "remote", "remove", "origin")
        copies.append(PartCopy(name=part.name, source_root=str(src), dest=str(dest),
                               source_commit=commit, source_dirty=bool(dirty), kind=part.kind,
                               is_default=part.is_default, registered=not implicit))
    return copies


# ---- the scratch database ------------------------------------------------------------------------

def _scalar(con: sqlite3.Connection, sql: str, args=()) -> object:
    try:
        row = con.execute(sql, args).fetchone()
    except sqlite3.Error:
        return None
    return row[0] if row else None


def read_state(db_path: Path, session_id: str) -> tuple[str, int]:
    """(session status, queue rows) — read-only."""
    con = connect_ro(db_path)
    try:
        status = _scalar(con, "SELECT status FROM sessions WHERE id = ?", (session_id,))
        queued = _scalar(con, "SELECT count(*) FROM queue_item WHERE session_id = ?", (session_id,))
        return str(status or ""), int(queued or 0)
    finally:
        con.close()


def collect(db_path: Path, session_id: str, prompt: str) -> dict:
    """What a finished run left in its database — read-only, after the server stopped."""
    con = connect_ro(db_path)
    try:
        # Sub-agents write into the same session, told apart only by `delegation_id`: a per-repo
        # report can be longer than the run's own answer, so they are excluded (and counted).
        sub = ("delegation_id IS NOT NULL" if "delegation_id" in
               {c[1] for c in con.execute("PRAGMA table_info(messages)")} else "0")
        rows = con.execute(f"SELECT role, content, seq, rowid, {sub} FROM messages "
                           "WHERE session_id = ? ORDER BY coalesce(seq, 0), rowid",
                           (session_id,)).fetchall()
        users = [(i, r) for i, r in enumerate(rows) if r[0] == "user" and not r[4]]
        task = next((i for i, r in users if (r[1] or "").strip() == prompt.strip()),
                    users[0][0] if users else -1)
        after = [r for r in rows[task + 1:] if r[0] in ANSWER_ROLES and (r[1] or "").strip()]
        cands = [r for r in after if not r[4]]
        best = max(cands, key=lambda r: (len(r[1]), r[2] or 0, r[3]), default=None)
        return {
            "answer": best[1] if best else "",
            "answer_role": best[0] if best else "",
            "answer_candidates": [{"role": r[0], "seq": r[2], "chars": len(r[1])} for r in cands],
            "answer_excluded_sub_agent_rows": len(after) - len(cands),
            "status": str(_scalar(con, "SELECT status FROM sessions WHERE id = ?", (session_id,)) or ""),
            "turns": _scalar(con, "SELECT count(*) FROM turn_metric WHERE session_id = ? "
                                  "AND delegation_id IS NULL", (session_id,)),
            "calls": _scalar(con, "SELECT count(*) FROM tool_events WHERE session_id = ?", (session_id,)),
            "sub_agents": _scalar(con, "SELECT count(*) FROM delegation WHERE session_id = ?",
                                  (session_id,)),
        }
    finally:
        con.close()


def model_summary(rows: dict[str, str]) -> dict:
    """Role model names and server ids — never an address or a key."""
    out = {k: rows[f"llm_{k}"] for k in ROLE_KEYS if rows.get(f"llm_{k}")}
    try:
        servers = json.loads(rows.get("llm_model_servers") or "[]")
        out["servers"] = [str(s.get("id")) for s in servers if isinstance(s, dict) and s.get("id")]
    except (ValueError, TypeError):
        out["servers"] = []
    return out


# ---- one run -------------------------------------------------------------------------------------

async def _call(http, method: str, url: str, body: dict | None = None) -> dict:
    resp = await http.request(method, url, json=body)
    resp.raise_for_status()
    data = resp.json() if resp.content else {}
    if isinstance(data, dict) and data.get("ok") is False:
        raise RunError(f"{method} {url}: {data.get('error') or 'refused'}")
    return data if isinstance(data, dict) else {}


async def _answer(http, bench: Benchmark, prompt: dict) -> dict:
    """Answer one pending prompt by the fixed policy; the record entry says how."""
    kind = str(prompt.get("type") or "")
    entry: dict = {"type": kind}
    if kind not in POLICY:
        entry["answered_with"] = None           # not answered: no policy for it
        return entry
    url, body = POLICY[kind]
    if kind == "clarify_requested":
        body = {"answer": bench.clarify_answer}
    await _call(http, "POST", url.format(id=prompt["id"]), body)
    entry["answered_with"] = body
    if kind == "clarify_requested":
        entry["question"] = str(prompt.get("question") or "")
        subs = [str(q.get("question") or "") for q in prompt.get("questions") or []
                if isinstance(q, dict)]
        if subs:
            entry["questions"] = subs
    return entry


async def _seed_project(http, project: SourceProject, copies: list[PartCopy], work_root: Path,
                        title: str) -> tuple[str, str]:
    created = await _call(http, "POST", "/api/projects",
                          {"name": project.name, "role": project.role, "root_dir": str(work_root)})
    pid = str(created["id"])
    patch = {k: v for k, v in (("goal", project.goal),
                               ("reasoning_effort", project.reasoning_effort)) if v}
    if patch:
        await _call(http, "PATCH", f"/api/projects/{pid}", patch)
    default = None
    for c in copies:
        if not c.registered:
            continue
        got = await _call(http, "POST", f"/api/projects/{pid}/parts",
                          {"name": c.name, "root_dir": c.dest, "kind": c.kind})
        if c.is_default:
            default = str(got["part"]["id"])
    if default:
        await _call(http, "PATCH", f"/api/projects/{pid}/parts/{default}", {"is_default": True})
    session = await _call(http, "POST", f"/api/projects/{pid}/sessions", {"title": title})
    return pid, str(session["id"])


async def run_once(bench: Benchmark, cond: Condition, index: int, *, out: Path, setup: Setup,
                   http=None, clock: Callable[[], float] = time.monotonic,
                   sleep=asyncio.sleep, poll_s: float = POLL_SECONDS,
                   code_condition: str = "") -> RunRecord:
    """One run on a fresh scratch instance and fresh clones. The scratch is stopped on every path;
    the answer is read from its database after the stop."""
    import httpx

    out = Path(out).resolve()
    tokens = set()
    while len(tokens) < 2:
        tokens.add(secrets.token_hex(4))
    work_token, scratch_token = sorted(tokens)
    work_root = out / "work" / work_token
    scratch_root = out / "scratch" / scratch_token
    rec = RunRecord(run_id=secrets.token_hex(6), benchmark=bench.id, condition=cond.name,
                    index=index, code_condition=code_condition or cond.name,
                    work_root=str(work_root), scratch_root=str(scratch_root),
                    started_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    model_summary=model_summary(setup.model_rows), effort=bench.effort)
    rec.code_commit, rec.code_dirty = commit_state(Path(cond.code))
    copies = prepare_work(setup.project, work_root)
    rec.work_root_real = os.path.realpath(work_root)
    rec.parts = [{"name": c.name, "dest": os.path.relpath(c.dest, work_root),
                  "source_commit": c.source_commit, "source_dirty": c.source_dirty} for c in copies]

    # The scratch's own bound: it stops itself past this even if this runner is killed or hangs.
    deadline = time.time() + bench.max_minutes * 60 + DEADLINE_MARGIN_S
    scratch = setup.scratch_factory(ScratchSpec(code=Path(cond.code), python=Path(setup.python),
                                                port=setup.port, root=scratch_root,
                                                deadline=deadline,
                                                allow_docker=setup.allow_docker))
    own_http = http is None
    if setup.allow_docker:
        rec.compose_project = scratch.env().get("COMPOSE_PROJECT_NAME", "")

    def hook_env() -> dict[str, str]:
        env = {k: v for k, v in scratch.env().items() if k not in RUNNER_ONLY_ENV}
        return {**env, "BENCH_RUN_ID": rec.run_id}
    setup_failed = False
    try:
        rec.effort_calibration = sorted(setup.effort_calibration)
        await scratch.prepare(setup.model_rows, effort_calibration=setup.effort_calibration)
        if own_http:
            http = httpx.AsyncClient(base_url=scratch.base_url, timeout=60)
        rec.project_id, rec.session_id = await _seed_project(http, setup.project, copies,
                                                             work_root, bench.title)
        if bench.setup:
            rec.setup_result = await asyncio.to_thread(_guarded_hook, bench.setup, work_root, hook_env())
            setup_failed = rec.setup_result["exit"] != 0
        if setup_failed:
            raise _SetupFailed()
        task = {"text": bench.prompt, "think": bench.think, "verify": bench.verify}
        if bench.effort:
            task["reasoning_effort"] = bench.effort
        await _call(http, "POST", f"/api/sessions/{rec.session_id}/tasks", task)
        start = clock()
        answered: set[str] = set()
        started = False
        while True:
            status, queued = read_state(scratch.db_path, rec.session_id)
            # "Has been active": seen queued/running, or already past `idle` — a run can go
            # queued → running → done between two polls and never be seen active.
            started = started or status in ACTIVE or status not in ("", "idle") or queued > 0
            if started and status not in ACTIVE and queued == 0:
                break
            pending = (await _call(http, "GET", f"/api/sessions/{rec.session_id}/pending")
                       ).get("pending") or []
            for p in pending:
                pid = str(p.get("id") or "")
                if pid and pid not in answered:
                    answered.add(pid)
                    rec.prompts.append(await _answer(http, bench, p))
            if clock() - start >= bench.max_minutes * 60:
                rec.timed_out = True
                await _call(http, "POST", f"/api/sessions/{rec.session_id}/stop")
                break
            await sleep(poll_s)
        rec.duration_s = round(clock() - start, 1)
    except _SetupFailed:
        pass
    finally:
        try:
            try:
                await scratch.stop()
            finally:
                if own_http and http is not None:
                    await http.aclose()
        finally:
            if bench.after:
                rec.after_result = await asyncio.to_thread(_guarded_hook, bench.after, work_root,
                                                           hook_env())
    got = collect(scratch.db_path, rec.session_id, bench.prompt)
    for k, v in got.items():
        setattr(rec, k, v)
    if setup_failed:
        rec.status = "setup_failed"
    return rec


# ---- n runs --------------------------------------------------------------------------------------

def read_records(out: Path) -> list[dict]:
    path = Path(out) / "runs.jsonl"
    if not path.is_file():
        return []
    return [json.loads(ln) for ln in path.read_text().splitlines() if ln.strip()]


def _append(out: Path, rec: RunRecord) -> None:
    with open(Path(out) / "runs.jsonl", "a") as f:
        f.write(json.dumps(asdict(rec), ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


async def run_benchmark(bench: Benchmark, conditions: list[Condition], n: int, out: Path,
                        calibrate: bool = False, *, setup: Setup, run=run_once,
                        **run_kwargs) -> list[RunRecord]:
    """n runs of every condition, sequential and interleaved (run i of every condition before run
    i+1 of any), each record appended to `out/runs.jsonl` as it finishes. A re-run skips every
    (condition, index) already recorded, so an interrupted benchmark resumes.

    `calibrate` runs ONE condition's code as two blind conditions, A and A′: identical code, whose
    difference is the spread any comparison must be read against."""
    out = Path(out)
    names = [c.name for c in conditions]
    if len(set(names)) != len(names):
        raise RunError("condition names must be unique")
    if calibrate:
        if len(conditions) != 1:
            raise RunError("--calibrate takes exactly one condition")
        base = conditions[0]
        plan = [(Condition("A", base.code), base.name), (Condition("A′", base.code), base.name)]
    else:
        plan = [(c, c.name) for c in conditions]
    out.mkdir(parents=True, exist_ok=True)
    meta_path = out / "benchmark.json"
    meta = {"id": bench.id, "title": bench.title,
            "path": str(bench.path) if bench.path else "", "calibrate": calibrate, "n": n,
            "conditions": [{"name": c.name, "code": str(c.code), "from": src} for c, src in plan]}
    if meta_path.is_file():
        old = json.loads(meta_path.read_text())
        if old.get("id") != bench.id or bool(old.get("calibrate")) != calibrate:
            raise RunError(f"{out} holds runs of benchmark {old.get('id')!r} "
                           f"(calibrate={old.get('calibrate')}); use another --out")
    done = {(r.get("condition"), r.get("index")) for r in read_records(out)}
    other = {r.get("benchmark") for r in read_records(out)} - {bench.id}
    if other:
        raise RunError(f"{out}/runs.jsonl holds runs of {sorted(other)}, not {bench.id!r}")
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
    records = []
    for index in range(n):
        for cond, src in plan:
            if (cond.name, index) in done:
                continue
            rec = await run(bench, cond, index, out=out, setup=setup, code_condition=src,
                            **run_kwargs)
            _append(out, rec)
            records.append(rec)
    return records
