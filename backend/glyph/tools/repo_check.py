"""`repo_check` — an investigation runs the repository's OWN test, lint and typecheck, and nothing else.

Issue text is written by people, and an investigation runs unattended on the person's machine. So it
never runs a command because an issue's text contains one, and never a free-form command at all: it
picks, by name, from what code found in the repository's own files (`detect_project_checks`, plus a
`typecheck` script the build-alias rule there would hide). Deploy, migrate, release and build scripts
are not offered even when the repository declares them: they act on the world, not on the question.
A `docker compose exec` check runs inside the person's own running containers — not offered either.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from pydantic import BaseModel, Field

from glyph.tools.base import Tool

#: The names `detect_project_checks` gives that answer "does it work", and not "ship it".
_ALLOWED_NAMES = {"npm test", "npm lint", "npm typecheck", "npm type-check", "npm test:all",
                  "npm verify:all", "npm verify", "npm tests", "pytest", "pest tests",
                  "phpunit tests", "artisan test", "phpstan", "psalm"}
_DOCKER_EXEC = ("docker compose exec", "docker-compose exec")
RUN_TIMEOUT_S = 600


def allowed_check(check: dict) -> bool:
    cmd = (check.get("cmd") or "").lower()
    # A subproject's check is named "npm test (frontend)": judge it by its base name.
    base = (check.get("name") or "").split(" (", 1)[0]
    return base in _ALLOWED_NAMES and not any(d in cmd for d in _DOCKER_EXEC)


class RepoCheckArgs(BaseModel):
    name: str = Field(..., description="Which of the repository's own checks to run, by its name.")


class RepoCheckTool(Tool):
    name = "repo_check"
    description = ("Run one of this repository's own checks (its tests, lint or typecheck) by name, in "
                   "the copy you are investigating. Call it with a name it does not know to see the list.")
    args_model = RepoCheckArgs

    def __init__(self, root: str = ""):
        self.root = root

    def available(self) -> list[dict]:
        from glyph.agent.accept_runner import detect_project_checks
        checks = [c for c in detect_project_checks(self.root) if allowed_check(c)]
        names = {c["name"] for c in checks}
        pkg = Path(self.root) / "package.json"
        try:
            scripts = (json.loads(pkg.read_text(encoding="utf-8")).get("scripts") or {}) if pkg.is_file() else {}
        except (ValueError, OSError):
            scripts = {}
        for name in ("typecheck", "type-check"):
            if name in scripts and f"npm {name}" not in names:
                checks.append({"type": "command", "cmd": f"npm run {name}", "name": f"npm {name}"})
                names.add(f"npm {name}")
        return checks

    async def run(self, args: RepoCheckArgs) -> dict:
        checks = self.available()
        chosen = next((c for c in checks if c["name"] == (args.name or "").strip()), None)
        if chosen is None:
            known = ", ".join(c["name"] for c in checks) or "none — this repository declares no test, lint or typecheck"
            return {"ok": False, "error": f"run one of: {known}"}
        from glyph.github.desk_proof import _resolve_check_cmd
        from glyph.github.desk_recipe import env_at
        from glyph.tools.captured import run_shell_captured
        cmd = _resolve_check_cmd(self.root, chosen["name"], chosen["cmd"])
        try:
            async with asyncio.timeout(RUN_TIMEOUT_S):
                code, output = await run_shell_captured(cmd, cwd=self.root, env=env_at(self.root) or None)
        except TimeoutError:
            return {"ok": False, "name": chosen["name"], "error": f"timed out after {RUN_TIMEOUT_S}s"}
        return {"ok": True, "name": chosen["name"], "exit_code": code, "output": output[-20000:]}
