"""A compact, deterministic 'project map' for a working directory — top-level structure,
detected stack, and build/test commands — injected into the system prompt as headlines so the
model doesn't have to re-explore the structure on every task. Fast (no LLM, top-level only)."""
from __future__ import annotations

import json
import os
from pathlib import Path

_SKIP = {"node_modules", ".git", "dist", "build", ".venv", "venv", "__pycache__", ".next",
         "target", "vendor", ".turbo", "coverage", ".cache", ".idea", ".vscode"}
_KEEP_DOT = {".gitignore", ".env.example", ".github"}
_FRAMEWORKS = ("next", "react", "vue", "svelte", "@angular/core", "express", "fastify",
               "@nestjs/core", "vite", "astro", "remix", "@payloadcms/next", "payload")
_DIGEST_CAP = 3000  # ~750 tokens; cap so digest can't dominate an 8k-window model


def _toplevel(work_dir: str, limit: int = 40) -> list[str]:
    try:
        entries = sorted(os.listdir(work_dir))
    except Exception:
        return []
    out: list[str] = []
    for e in entries:
        if e in _SKIP:
            continue
        if e.startswith(".") and e not in _KEEP_DOT:
            continue
        out.append(e + "/" if os.path.isdir(os.path.join(work_dir, e)) else e)
        if len(out) >= limit:
            out.append("…")
            break
    return out


def build_digest(work_dir: str) -> str:
    """Return a short markdown digest of the project, or '' if the dir is unreadable."""
    wd = Path(work_dir)
    if not wd.is_dir():
        return ""
    lines: list[str] = []
    top = _toplevel(work_dir)
    if top:
        lines.append("Structure (top level): " + ", ".join(top))

    pkg = wd / "package.json"
    if pkg.is_file():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
            deps = {**data.get("dependencies", {}), **data.get("devDependencies", {})}
            fw = [f for f in _FRAMEWORKS if f in deps]
            lines.append("Stack: Node/JS" + (f" — {', '.join(fw)}" if fw else "") + ".")
            scripts = list((data.get("scripts") or {}).keys())
            if scripts:
                lines.append("npm/pnpm scripts: " + ", ".join(scripts[:12]))
        except Exception:
            pass
    if (wd / "pyproject.toml").is_file() or (wd / "requirements.txt").is_file() or (wd / "setup.py").is_file():
        lines.append("Stack: Python.")
    if (wd / "Cargo.toml").is_file():
        lines.append("Stack: Rust (cargo build/test/run).")
    if (wd / "go.mod").is_file():
        lines.append("Stack: Go (go build/test).")

    mk = wd / "Makefile"
    if mk.is_file():
        try:
            targets = [ln.split(":", 1)[0] for ln in mk.read_text(encoding="utf-8").splitlines()
                       if ln and ":" in ln and not ln[0].isspace() and not ln.startswith((".", "#"))]
            if targets:
                lines.append("Make-targets: " + ", ".join(targets[:12]))
        except Exception:
            pass
    if (wd / "Dockerfile").is_file() or (wd / "docker-compose.yml").is_file():
        lines.append("Containeriseret (Docker).")
    result = "\n".join(lines)
    if len(result) > _DIGEST_CAP:
        result = result[:_DIGEST_CAP].rstrip() + "\n… (truncated)"
    return result


def project_headline(work_dir: str, parts: list[tuple[str, str]] | None = None) -> str:
    """The project map injected into the system prompt: the fast deterministic digest.

    `parts` — (name, root_dir) for every part of the session's PROJECT (not just `work_dir`),
    exactly the shape `agent.engine.build_workdir_note` already takes. With 0 or 1 usable parts
    that IS the whole project and this is `build_digest(work_dir)`, unchanged. With 2+ it is one
    labeled section per repository, because a headline built from `work_dir` alone describes one
    quarter of a four-repo solution and calls it the whole map.

    The composition used to live in `atlas_project.composed_headline` and was deleted with the
    atlas, taking the multi-repo map with it. Nothing here reads an atlas: the parts and their
    roots are enough, and each section is the same deterministic digest the single-repo case gets.
    A part whose directory cannot be read still gets a labeled section saying so — never dropped
    silently, or a map missing a repository reads as a project that does not have one.

    Capped as a whole, not per part: `_DIGEST_CAP` exists so the map cannot dominate a small
    model's window, and N repositories must not multiply it by N."""
    roots = [(str(n), str(r)) for n, r in (parts or []) if str(r or "").strip()]
    if len(roots) < 2:
        return build_digest(work_dir)
    sections = []
    for name, root in roots:
        label = name or root
        digest = build_digest(root).strip()
        sections.append(f"## {label} ({root})\n{digest}" if digest
                        else f"## {label} ({root})\n(directory could not be read)")
    out = "\n\n".join(sections)
    if len(out) > _DIGEST_CAP:
        out = out[:_DIGEST_CAP].rstrip() + "\n… (truncated)"
    return out
