"""python -m glyph.bench {run,sheet,unblind}

    run <bench.toml> --condition NAME=<code path> [--condition …]
        (--project REF | --repo PATH) --source-db PATH --out DIR
        [--n 3] [--port 8799] [--python <venv python>] [--calibrate] [--allow-missing-keys]

`--source-db` has no default: the person names the database settings are read from. Keys are
never read from it — only which servers had one, so a run that would silently go without a key is
refused by id before anything boots (`GLYPH_API_KEYS` is the only way a key reaches a scratch).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from glyph import model_servers
from glyph.bench import source
from glyph.bench.definition import DefinitionError, load
from glyph.bench.run import Condition, RunError, Setup, WorkError, run_benchmark
from glyph.bench.scratch import ScratchError, check_port


def _fail(msg: str) -> int:
    print(f"glyph.bench: {msg}", file=sys.stderr)
    return 2


def missing_keys(source_db: Path, settings: dict[str, str], env_value: str | None) -> list[str]:
    """Servers that had a key in the source and have none in `GLYPH_API_KEYS`. `"primary"` and the
    first server's own id name the same server."""
    had = source.servers_with_keys(source_db)
    first = source.first_server_id(settings)
    given = set(model_servers.env_keys(env_value))
    if "primary" in given or first in given:
        given |= {"primary", first}
    return [sid for sid in had if sid not in given]


def _conditions(raw: list[str]) -> list[Condition]:
    out = []
    for item in raw:
        name, sep, path = item.partition("=")
        if not sep or not name.strip() or not path.strip():
            raise RunError(f"--condition wants NAME=<code path>, not {item!r}")
        code = Path(path).expanduser().resolve()
        if not (code / "backend" / "glyph").is_dir():
            raise RunError(f"condition {name!r}: {code} has no backend/glyph — not a Glyph checkout")
        out.append(Condition(name.strip(), code))
    return out


def _repo_project(repo: str) -> source.SourceProject:
    path = Path(repo).expanduser().resolve()
    if not path.is_dir():
        raise RunError(f"no directory at {path}")
    return source.SourceProject(name=path.name, root_dir=str(path), parts=[])


def run_cancellable(coro):
    """Run `coro` so SIGTERM and SIGHUP cancel it like Ctrl-C does: the run's `finally` then stops
    its scratch. Python's default handlers end the process without running any `finally`, and a
    scratch in its own session gets none of these signals (its own watchdog is the last resort)."""
    import signal

    async def main():
        task = asyncio.current_task()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGHUP):
            loop.add_signal_handler(sig, task.cancel)
        return await coro
    return asyncio.run(main())


def cmd_run(args) -> int:
    try:
        bench = load(args.bench)
        conditions = _conditions(args.condition)
        if args.n < 1:
            raise RunError("--n must be at least 1")
        check_port(args.port)
        db = Path(args.source_db).expanduser()
        if not db.is_file():
            raise RunError(f"no source database at {db}")
        if bench.source == "project":
            if not args.project or args.repo:
                raise RunError(f"{bench.id} runs on a project: give --project <id or name>")
            project = source.read_project(db, args.project)
        else:
            if not args.repo or args.project:
                raise RunError(f"{bench.id} runs on a repository: give --repo <path>")
            project = _repo_project(args.repo)
        rows = source.read_model_settings(db)
        missing = missing_keys(db, rows, os.environ.get("GLYPH_API_KEYS"))
        if missing and not args.allow_missing_keys:
            return _fail("these servers had a key in the source database and have none in "
                         f"GLYPH_API_KEYS: {', '.join(missing)}. Set GLYPH_API_KEYS "
                         "('{\"<id>\": \"<key>\"}', or one bare key for the primary), or pass "
                         "--allow-missing-keys to run without them.")
        from glyph.agent import effort_calibration
        calibration = source.read_effort_calibration(effort_calibration.path(), rows)
        print(f"effort levels carried for {len(calibration)} model(s) on the seeded servers"
              if calibration else "no measured effort levels for the seeded servers: each scratch "
              "measures them in the background, beside the run")
        setup = Setup(project=project, model_rows=rows, python=Path(args.python), port=args.port,
                      allow_docker=args.allow_docker, effort_calibration=calibration)
        records = run_cancellable(run_benchmark(bench, conditions, args.n, Path(args.out),
                                                calibrate=args.calibrate, setup=setup))
    except (asyncio.CancelledError, KeyboardInterrupt):
        _fail("interrupted; the scratch in progress was stopped. Run the same command again "
              "to resume.")
        return 130
    except (DefinitionError, RunError, ScratchError, WorkError, source.SourceError,
            FileNotFoundError) as exc:
        return _fail(str(exc))
    for r in records or []:
        print(f"run {r.condition} #{r.index}: {r.status}"
              f"{' (timed out)' if r.timed_out else ''}, {len(r.answer)} chars")
    print(f"records in {Path(args.out) / 'runs.jsonl'}")
    return 0


def cmd_sheet(args) -> int:
    from glyph.bench.sheet import make_sheet
    try:
        make_sheet(Path(args.out), seed=args.seed, repeats=args.repeats)
    except (RunError, DefinitionError, FileExistsError, FileNotFoundError, ValueError) as exc:
        return _fail(str(exc))
    from glyph.bench.sheet import sheet_dir
    print(f"hand {sheet_dir(Path(args.out))}/ to the scorer: score sheet.md blind and fill "
          "scores.csv there. Nothing else in the run directory is for the scorer.")
    return 0


def cmd_unblind(args) -> int:
    from glyph.bench.sheet import unblind
    try:
        from glyph.bench.sheet import sheet_dir
        print(unblind(Path(args.out), Path(args.scores or sheet_dir(Path(args.out)) / "scores.csv"),
                      calibration=Path(args.calibration) if args.calibration else None))
    except (RunError, FileNotFoundError, ValueError, KeyError) as exc:
        return _fail(str(exc))
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m glyph.bench")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run a benchmark n times on scratch instances")
    r.add_argument("bench")
    r.add_argument("--condition", action="append", required=True, metavar="NAME=PATH")
    r.add_argument("--project")
    r.add_argument("--repo")
    r.add_argument("--source-db", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--n", type=int, default=None)
    r.add_argument("--port", type=int, default=8799)
    r.add_argument("--python", default=sys.executable)
    r.add_argument("--calibrate", action="store_true")
    r.add_argument("--allow-missing-keys", action="store_true")
    r.add_argument("--allow-docker", action="store_true",
                   help="let a scratch reach Docker (compose gets a project name of its own); "
                        "without it DOCKER_HOST points at a socket that does not exist")
    r.set_defaults(func=cmd_run)
    s = sub.add_parser("sheet", help="write the blind sheet, its key and a scores template")
    s.add_argument("out")
    s.add_argument("--seed", type=int, default=None)
    s.add_argument("--repeats", type=int, default=2)
    s.set_defaults(func=cmd_sheet)
    u = sub.add_parser("unblind", help="join the scores with the key and write report.md")
    u.add_argument("out")
    u.add_argument("--scores")
    u.add_argument("--calibration", metavar="DIR",
                   help="the out dir of a scored --calibrate run of the same benchmark and model")
    u.set_defaults(func=cmd_unblind)
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.cmd == "run" and args.n is None:
        try:
            args.n = load(args.bench).n
        except DefinitionError as exc:
            return _fail(str(exc))
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
