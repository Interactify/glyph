"""Glyph CLI — a thin client over the running backend (same REST/WebSocket API as
the desktop app, so it shares projects, sessions, queue and state).

Usage:
  glyph [-p PROJECT] [--resume SESSION] [--theme ID]   # the inline session (no subcommand)
  glyph app [--background] [--window] # start the gateway (if needed) and open the web UI
  glyph install-app                   # install a Glyph.app (macOS) or .desktop launcher (Linux)
  glyph status                        # what is running (gateway, search, dev server)
  glyph serve                         # run the backend server (reclaims a stale port)
  glyph stop [--all]                  # stop the gateway; --all also takes search + dev server
  glyph projects                      # list projects
  glyph projects new "Webshop"        # create a project
  glyph parts [--project ID]          # list a project's repositories
  glyph parts add NAME DIR [--project ID]      # add a repository
  glyph parts rm NAME-OR-ID [--project ID]     # remove one
  glyph parts default NAME-OR-ID [--project ID]  # make one the default
  glyph parts link [--project ID]      # adopt each part as the GitHub repo it already is
  glyph integrations [--project ID]        # show the last cross-repo integration scan
  glyph integrations scan [--project ID]    # run one
  glyph picture [--project ID]             # the business picture, each claim with its source
  glyph picture answer KEY "words" [--project ID]   # answer a question Glyph asked
  glyph picture forget KEY [--project ID]  # forget a remembered answer
  glyph gaps [--all] [--project ID]         # what Glyph could not do on its own
  glyph system check [--allow-live] [--project ID]  # start every repository together for a test
  glyph system seams [--project ID]         # run the tests that cross a seam between repositories
  glyph system order [--show] [--project ID]  # the order a cross-repo change can deploy in, checked
  glyph orientation --part NAME-OR-ID [--project ID]   # show a part's orientation
  glyph orientation set --part NAME-OR-ID [--project ID]
      [--prefix GLOB=PREFIX ...] [--build-dir DIR ...] [--own-host HOST ...]
      [--evidence PATH ...] [--note TEXT]
      # what a part's repository turned out to be — path prefixes, build dirs, own hosts
  glyph sessions [--project ID]       # list sessions
  glyph sessions new "Title" [--project ID] [--part NAME]
  glyph session model <session_id> <server::model|default>   # keep a conversation on its own model
  glyph task <session_id> "do X"      # enqueue a task and stream it live
  glyph chat [--project ID] [--session ID]   # interactive streaming chat
  glyph queue                         # running + queued sessions
  glyph knowledge [--project ID]      # skills + memory
  glyph deliver <session_id>                    # per-part delivery status (branch/ahead/PR)
  glyph deliver <session_id> PART [--issue]     # push PART's branch and open a PR for it
  glyph search "query"
  glyph cron [--project ID]
  glyph cron add "task" --when "every Monday morning"   # a rhythm in your words
  glyph cron add "task" --every SECONDS                 # an interval, as before
  glyph cron run ID                   # run a schedule now (its next run stays)
  glyph settings                      # show LLM connection settings
"""
from __future__ import annotations

import argparse
import os
import json
import sys

from glyph import config

BASE = f"http://{config.SERVER_HOST}:{config.SERVER_PORT}"
WS = f"ws://{config.SERVER_HOST}:{config.SERVER_PORT}/ws"
DEFAULT_PROJECT = "default"


# ---- REST helpers --------------------------------------------------------
def _client():
    import httpx

    return httpx.Client(base_url=BASE, timeout=15)


def server_up() -> bool:
    import httpx

    try:
        return httpx.get(f"{BASE}/health", timeout=3).status_code == 200
    except Exception:
        return False


def require_server() -> None:
    if not server_up():
        print(f"Backend not reachable at {BASE}. Start it with:  glyph serve", file=sys.stderr)
        sys.exit(1)


# ---- streaming event formatting ------------------------------------------
def format_event(e: dict) -> str | None:
    """Return a line to print for an event, or None to ignore. assistant_token
    is handled separately (printed inline without a newline)."""
    t = e.get("type")
    if t == "run_started":
        return f"[task] {e.get('task', '')}" + (f"  ({e['model']})" if e.get("model") else "")
    if t == "tool_call_start":
        return f"  → {e['tool']}({e.get('args_raw', '')})"
    if t == "tool_call_result":
        mark = "✓" if e.get("ok") else "✗"
        ms = e.get("ms")
        dur = f" ({ms}ms)" if ms is not None else ""
        return f"  {mark} {e['tool']}: {e.get('summary', '')}{dur}"
    if t == "knowledge_learned":
        items = (e.get("skills") or []) + (e.get("memory") or [])
        return f"  [learned] {'; '.join(items)}" if items else None
    if t == "context_compressed":
        return "  [context compressed]"
    if t == "approval_requested":
        return f"  [approval needed] {e.get('command', '')} — resolve in the app"
    if t == "run_error":
        return f"\n[error] {e.get('message', '')}"
    return None


async def stream_task(session_id: str, text: str) -> None:
    import httpx
    import websockets

    async with websockets.connect(WS) as ws:
        # enqueue only after the socket is open, so we don't miss events
        httpx.post(f"{BASE}/api/sessions/{session_id}/tasks", json={"text": text}, timeout=15)
        while True:
            event = json.loads(await ws.recv())
            if event.get("session_id") not in (session_id, None):
                continue
            if event.get("type") == "assistant_token":
                sys.stdout.write(event["delta"])
                sys.stdout.flush()
                continue
            if event.get("type") == "assistant_message_complete":
                print()
                continue
            line = format_event(event)
            if line:
                print(line, flush=True)
            if event.get("type") in ("run_finished", "run_error"):
                break


# ---- commands ------------------------------------------------------------
def cmd_serve(_args):
    _rebuild_stale_ui()
    from glyph.server import main

    main()


def cmd_app(args):
    from glyph.launcher import launch_app

    code = launch_app(
        browser=bool(getattr(args, "browser", False)),
        background=bool(getattr(args, "background", False)),
        window=bool(getattr(args, "window", False)),
    )
    if code:
        sys.exit(code)


def cmd_install_app(_args):
    from glyph.launcher import install_desktop_launcher

    created = install_desktop_launcher()
    print(f"Installed Glyph app launcher at: {created}")
    if sys.platform == "darwin":
        print("Open it from Spotlight (⌘Space → Glyph), Finder, or drag it to your Dock.")
    else:
        print("Open Glyph from your application launcher menu.")


def _rebuild_stale_ui(env=os.environ, echo=print) -> None:
    """Build or rebuild frontend/dist before serving it when missing or older than the sources.

    Skipped with GLYPH_NO_UI_BUILD=1, and whenever a build cannot run here (no node_modules) — the
    app's own banner then still says the interface is old."""
    if env.get("GLYPH_NO_UI_BUILD"):
        return
    from glyph import ui_build
    status = ui_build.ui_status()
    missing = ("ui_built" in status and status["ui_built"] is None
               and not os.path.isdir(ui_build.dist_dir()))
    if not status.get("ui_stale") and not missing:
        return
    if missing and ui_build.can_build() is not None:
        return
    echo("Building the web interface before starting…" if missing else
         "The interface is older than the code — rebuilding it before starting…")
    if ui_build.build_blocking(echo=echo):
        echo("  Interface built." if missing else "  Interface rebuilt.")


def cmd_status(_args):
    """What is up right now. The question you actually have when Ctrl+C stops working."""
    from glyph import lifecycle

    procs = lifecycle.status()
    width = max(len(p.name) for p in procs)
    for proc in procs:
        mark = "●" if proc.running else "○"
        pids = f"  [pid {', '.join(map(str, proc.pids))}]" if proc.pids else ""
        flag = "  ⚠ orphaned" if proc.orphaned else ""
        print(f"  {mark} {proc.name.ljust(width)}  {proc.detail}{pids}{flag}")
    orphans = [p.name for p in procs if p.orphaned]
    if orphans:
        print(f"\n  Orphaned: {', '.join(orphans)} — the shell that started it is gone, so Ctrl+C")
        print("  cannot reach it. Stop it with:  glyph stop --all")
    elif not procs[0].running:
        print("\n  Start the gateway with:  glyph serve")
        print("  Then everything else is a client of it —  glyph chat  for the terminal UI.")


def cmd_stop(args):
    from glyph import config, lifecycle

    include_unowned = bool(getattr(args, "all", False))
    result = lifecycle.stop_all(include_unowned=include_unowned)

    server = result.get(lifecycle.SERVER) or []
    if server:
        print(f"Stopped the gateway (PID {', '.join(map(str, server))}).")
    else:
        print(f"No gateway was running on port {config.SERVER_PORT}.")
    if result.get(lifecycle.SEARXNG):
        print("Stopped the search container.")
    if include_unowned:
        dev = result.get(lifecycle.DEV_SERVER) or []
        print(f"Stopped the frontend dev server (PID {', '.join(map(str, dev))})."
              if dev else "No frontend dev server was running.")
    elif lifecycle.dev_server_status().running:
        # the thing that stranded today — say it plainly rather than leave it printing into a
        # terminal that can no longer stop it
        print("A frontend dev server is still running. Glyph did not start it, so it was left "
              "alone — use  glyph stop --all  to take it too.")


def cmd_projects(args):
    require_server()
    with _client() as c:
        if args.name:
            p = c.post("/api/projects", json={"name": " ".join(args.name)}).json()
            print(f"created {p['id'][:8]}  {p['name']}")
        else:
            for p in c.get("/api/projects").json():
                print(f"{p['id'][:8]}  {p['name']}")


def cmd_sessions(args):
    require_server()
    with _client() as c:
        pid = args.project or DEFAULT_PROJECT
        if args.title:
            body = {"title": " ".join(args.title)}
            # --part names WHICH repository of a multi-repo solution the session works in. Without
            # it the CLI could only ever land in the default part.
            if getattr(args, "part", None):
                parts = c.get(f"/api/projects/{pid}/parts").json()["parts"]
                match = next((p for p in parts
                              if p["id"] == args.part or p["name"] == args.part), None)
                if not match:
                    print(f"no part named or id'd {args.part!r}", file=sys.stderr)
                    sys.exit(1)
                body["part_id"] = match["id"]
            s = c.post(f"/api/projects/{pid}/sessions", json=body).json()
            print(f"created {s['id'][:8]}  {s['title']}  {s.get('working_dir', '')}")
        else:
            for s in c.get(f"/api/projects/{pid}/sessions").json():
                cat = f" [{s['category']}]" if s.get("category") else ""
                print(f"{s['id'][:8]}  {s['status']:<8} {s['title']}{cat}")


def cmd_task(args):
    import asyncio

    require_server()
    asyncio.run(stream_task(args.session, " ".join(args.text)))


def cmd_chat(args):
    require_server()
    from glyph.tui import run_chat

    run_chat(args.project, args.session)


def cmd_queue(_args):
    require_server()
    with _client() as c:
        items = c.get("/api/queue").json()
        if not items:
            print("(queue empty)")
        for q in items:
            print(f"{q['status']:<8} {q['title']}  ·  {q['project']}")


def cmd_knowledge(args):
    require_server()
    with _client() as c:
        data = c.get("/api/knowledge", params={"project_id": args.project or DEFAULT_PROJECT}).json()
        print("# Skills")
        for s in data["skills"]:
            print(f"- [{s['tier']}] {s['name']}: {s['description']}")
        print("# Memory")
        for tier in ("global", "project"):
            for fact in data["memory"].get(tier, []):
                print(f"- [{tier}] {fact}")


def cmd_tools(args):
    require_server()
    with _client() as c:
        if args.op in ("enable", "disable") and args.name:
            enabled = args.op == "enable"
            c.patch("/api/tools", json={"project_id": args.project, "name": args.name,
                                        "enabled": enabled})
            print(f"{'enabled' if enabled else 'disabled'} tool {args.name}")
        else:
            tools = c.get("/api/tools", params={"project_id": args.project}).json()
            for t in tools:
                mark = "on " if t["enabled"] else "off"
                danger = " ⚠" if t.get("dangerous") else "  "
                print(f"[{mark}]{danger} {t['name']:<14} — {t.get('description', '')}")


def cmd_skill(args):
    require_server()
    if args.op not in ("enable", "disable") or not args.name:
        print("usage: glyph skill enable|disable <name>", file=sys.stderr)
        sys.exit(2)
    enabled = args.op == "enable"
    with _client() as c:
        c.patch("/api/skills", json={"project_id": args.project, "name": args.name,
                                     "enabled": enabled})
        print(f"{'enabled' if enabled else 'disabled'} skill {args.name}")


def cmd_desk(args):
    """Show a repository's issue desk, or change the parts given (the rest stay as they are)."""
    require_server()
    with _client() as c:
        repos = c.get("/api/github/repos").json()
        cur = next((r for r in repos if r.get("slug") == args.slug), None)
        if cur is None:
            print(f"error: unknown repository: {args.slug}", file=sys.stderr)
            sys.exit(1)
        mode = "autopilot" if cur.get("desk_mode") == "fix" and cur.get("desk_hunt") else cur.get("desk_mode")
        if not any([args.mode, args.scope, args.branch is not None, args.project]):
            print(f"{args.slug}: {mode or 'off'} · {cur.get('desk_scope', 'all')} · "
                  f"branch {cur.get('desk_branch') or '-'} · project {cur.get('desk_project_id') or '-'}")
            return
        body = {"mode": args.mode or mode or "off",
                "scope": args.scope or cur.get("desk_scope") or "all",
                "branch": args.branch if args.branch is not None else (cur.get("desk_branch") or ""),
                "project_id": args.project or cur.get("desk_project_id") or ""}
        res = c.put(f"/api/github/repos/{args.slug}/desk", json=body).json()
    if not res.get("ok"):
        print(f"error: {res.get('error', 'could not set the desk')}", file=sys.stderr)
        sys.exit(1)
    d = res["desk"]
    print(f"{args.slug}: {d['mode']} · {d['scope']} · branch {d['branch'] or '-'}")


def cmd_desk_hunts(args):
    from datetime import datetime
    require_server()
    with _client() as c:
        for h in c.get(f"/api/github/repos/{args.slug}/hunts").json().get("hunts", []):
            when = datetime.fromtimestamp(h["last_at"]).strftime("%Y-%m-%d %H:%M") if h.get("last_at") else "-"
            print(f"{h['part']}  {when}  {h['result']}")


def cmd_desk_status(args):
    """What the issue desk saw and does for a project: each repository's last pass and its issues."""
    from datetime import datetime
    require_server()
    with _client() as c:
        res = c.get(f"/api/projects/{args.project_id}/desk").json()
    if res.get("error"):
        print(f"desk error: {res['error'].get('error')}")
    if not res.get("repos"):
        print("no repository of this project is on the issue desk")
    for r in res.get("repos", []):
        when = datetime.fromtimestamp(r["checked_at"]).strftime("%H:%M") if r.get("checked_at") else None
        how = "not checked yet" if when is None else (f"checked {when}" if r.get("ok") else f"{when}: {r['error']}")
        print(f"{r['slug']}  {r['mode']} → {r['branch'] or '-'}  {how}")
        for i in r["issues"]:
            print(f"  #{i['number']}  {i['state']}  {i['title']}")
        for i in r["skipped"]:
            print(f"  #{i['number']}  skipped: {i['reason']}  {i['title']}")


def cmd_desk_history(args):
    """Everything the issue desk found, fixed, tested and merged for a project, newest first."""
    from datetime import datetime
    require_server()
    with _client() as c:
        res = c.get(f"/api/projects/{args.project_id}/desk/history", params={"limit": args.limit}).json()
    t = res["totals"]
    print(f"{t['found']} found by Glyph, {t['merged']} merged, {t['now']} in progress, {t['you']} waiting for you")
    for i in res["items"]:
        day = datetime.fromtimestamp(i["at"]).strftime("%Y-%m-%d %H:%M")
        if i["type"] != "issue":
            print(f"{day}  {i['type']}  {i.get('area') or ''}  " + ", ".join(f"#{n}" for n in i["filed"]))
            continue
        runs = ", ".join({"passed": "test passed", "problems": "test found problems"}.get(
            r["outcome"], {"test_pr": "test"}.get(r["kind"], r["kind"])) for r in i["runs"])
        print(f"{day}  #{i['number']}  {i['state']}  {i['title']}" + (f"  [{runs}]" if runs else ""))
    if res["more"]:
        print(f"… {res['more']} older (--limit)")


def cmd_desk_branches(args):
    require_server()
    with _client() as c:
        if args.create:
            made = c.post(f"/api/github/repos/{args.slug}/branches", json={"name": args.create}).json()
            if not made.get("ok"):
                print(f"error: {made.get('error', 'could not create the branch')}", file=sys.stderr)
                sys.exit(1)
            print(f"created {made['branch']} from {made['from']}" if made["created"]
                  else f"{made['branch']} already exists")
            return
        res = c.get(f"/api/github/repos/{args.slug}/branches").json()
    if not res.get("ok"):
        print(f"error: {res.get('error', 'could not list branches')}", file=sys.stderr)
        sys.exit(1)
    for b in res["branches"]:
        print(f"{b}{'   (suggested)' if b == res.get('suggested') else ''}")


def cmd_github(args):
    """GitHub connections: status; connect (the app flow needs a browser — or an app id and its key
    file for an app made by hand); disconnect."""
    require_server()
    with _client() as c:
        if args.op == "status":
            st = c.get("/api/github/status").json()
            for conn in st.get("connections", []):
                repos = f"  {conn['repos']} repositories" if conn.get("repos") is not None else ""
                who = conn.get("owner") or "personal access token"
                print(f"{who}  {conn['kind']}  {conn['state']}  {conn.get('bot_login') or '-'}{repos}")
            if not st.get("connections"):
                print("no GitHub connection — connect one in Repos")
            return
        if args.op == "connect":
            if not (args.app_id and args.key_file):
                print(f"connecting {args.owner} needs a browser: open Repos in Glyph and press Connect GitHub. "
                      "For an app made by hand: glyph github connect <owner> --app-id <id> --key-file <app.pem>")
                return
            with open(args.key_file, encoding="utf-8") as f:
                pem = f.read()
            res = c.post("/api/github/app/manual",
                         json={"owner": args.owner, "app_id": int(args.app_id), "pem": pem}).json()
            if not res.get("ok"):
                print(f"error: {res.get('error', 'could not connect')}", file=sys.stderr)
                sys.exit(1)
            print(f"connected {res['owner']} as {res['bot_login']}")
            return
        res = c.delete(f"/api/github/app/{args.owner}").json()
    if not res.get("ok"):
        print(f"error: {res.get('error', 'could not disconnect')}", file=sys.stderr)
        sys.exit(1)
    print(f"disconnected {args.owner} — the app is still on GitHub: {res['manage_url']}")


def cmd_deploy(args):
    """The project's beta deploys: list, the scripts Glyph found, confirm one, remove one."""
    require_server()
    with _client() as c:
        if args.op == "list":
            for d in c.get(f"/api/projects/{args.project_id}/deploys").json().get("deploys", []):
                print(f"{d['id'][:8]}  {d['folder']} {d['command']} → {d['beta_url']} · "
                      f"covers {', '.join(d['parts']) or '-'} · {d['state']}"
                      + (" · script changed since it was confirmed" if d.get("changed") else ""))
        elif args.op == "candidates":
            for cand in c.get(f"/api/projects/{args.project_id}/deploy/candidates").json().get("candidates", []):
                warn = f"  ⚠ {cand['warning']}" if cand["warning"] else ""
                print(f"{cand['folder']}  {cand['command']}  url {cand['suggested_url'] or '-'}  "
                      f"covers {', '.join(cand['covers']) or '-'}{warn}")
        elif args.op == "confirm":
            folder, command, url = (args.rest + ["", "", ""])[:3]
            res = c.put(f"/api/projects/{args.project_id}/deploys",
                        json={"folder": folder, "command": command, "beta_url": url,
                              "parts": [p for p in (args.parts or "").split(",") if p]}).json()
            if not res.get("ok"):
                print(f"error: {res.get('error', 'could not confirm the deploy')}", file=sys.stderr)
                sys.exit(1)
            print(f"confirmed {res['deploy']['id'][:8]}: {command} → {url}")
        elif args.op == "remove":
            c.delete(f"/api/projects/{args.project_id}/deploys/{(args.rest or [''])[0]}")
            print("removed")
        elif args.op == "accounts":
            st = c.get(f"/api/projects/{args.project_id}/beta-accounts").json()
            print(f"glyph-user: {st.get('user')}  glyph-admin: {st.get('admin')}")
        elif args.op == "make-accounts":
            res = c.post(f"/api/projects/{args.project_id}/beta-accounts",
                         json={"deploy_id": (args.rest or [''])[0]}).json()
            if not res.get("ok"):
                print(f"error: {res.get('error', 'could not start')}", file=sys.stderr)
                sys.exit(1)
            print(f"session {res['session_id']} creates Glyph's beta accounts — open it to watch")


def cmd_project(args):
    require_server()
    with _client() as c:
        if args.op == "role":
            c.patch(f"/api/projects/{args.project_id}", json={"role": " ".join(args.value)})
            print(f"set role for project {args.project_id[:8]}")
        elif args.op == "worker":
            ref = " ".join(args.value).strip()
            c.patch(f"/api/projects/{args.project_id}", json={"desk_worker_model": ref})
            print(f"issue desk worker for {args.project_id[:8]}: {ref or 'inherit Settings'}")
        elif args.op == "tester":
            ref = " ".join(args.value).strip()
            c.patch(f"/api/projects/{args.project_id}", json={"desk_tester_model": ref})
            print(f"issue desk tester for {args.project_id[:8]}: {ref or 'inherit Settings'}")
        else:  # pragma: no cover - argparse enforces choices
            print("usage: glyph project role <project_id> <text...>", file=sys.stderr)
            sys.exit(2)


def cmd_session(args):
    require_server()
    with _client() as c:
        if args.op == "delete":
            c.delete(f"/api/sessions/{args.session_id}")
            print(f"deleted session {args.session_id[:8]}")
        elif args.op == "stop":
            c.post(f"/api/sessions/{args.session_id}/stop")
            print(f"stopped session {args.session_id[:8]}")
        elif args.op == "pin":
            c.patch(f"/api/sessions/{args.session_id}", json={"pinned": True})
            print(f"pinned session {args.session_id[:8]}")
        elif args.op == "unpin":
            c.patch(f"/api/sessions/{args.session_id}", json={"pinned": False})
            print(f"unpinned session {args.session_id[:8]}")
        elif args.op == "rename":
            c.patch(f"/api/sessions/{args.session_id}", json={"title": " ".join(args.value)})
            print(f"renamed session {args.session_id[:8]}")
        elif args.op == "category":
            c.patch(f"/api/sessions/{args.session_id}", json={"category": " ".join(args.value)})
            print(f"set category for session {args.session_id[:8]}")
        elif args.op == "model":
            ref = " ".join(args.value).strip()
            if not ref:
                print("usage: glyph session model <id> <server::model|default>", file=sys.stderr)
                sys.exit(2)
            r = c.patch(f"/api/sessions/{args.session_id}",
                        json={"model": "" if ref == "default" else ref})
            if r.status_code >= 400:
                try:
                    why = r.json().get("error")
                except ValueError:
                    why = None
                print(why or f"refused ({r.status_code})", file=sys.stderr)
                sys.exit(1)
            print(f"session {args.session_id[:8]} follows the default model" if ref == "default"
                  else f"session {args.session_id[:8]} uses {ref}")
        else:  # pragma: no cover - argparse enforces choices
            print("usage: glyph session pin|unpin|rename|category|model|stop|delete <id> [value]",
                  file=sys.stderr)
            sys.exit(2)


def cmd_vars(args):
    require_server()
    pid = args.project or DEFAULT_PROJECT
    with _client() as c:
        if args.op == "set":
            c.put(f"/api/projects/{pid}/vars",
                  json={"key": args.key, "value": args.value, "secret": args.secret})
            print(f"set {'secret ' if args.secret else ''}{args.key}")
        elif args.op == "delete":
            c.delete(f"/api/projects/{pid}/vars/{args.key}")
            print(f"deleted {args.key}")
        else:  # list
            vars = c.get(f"/api/projects/{pid}/vars").json()
            if not vars:
                print("(no vars)")
            for v in vars:
                if v["secret"]:
                    print(f"{v['key']} = (secret)")
                else:
                    print(f"{v['key']} = {v['value']}")


def cmd_parts(args):
    require_server()
    pid = args.project or DEFAULT_PROJECT
    with _client() as c:
        if args.op == "add":
            res = c.post(f"/api/projects/{pid}/parts",
                        json={"name": args.name, "root_dir": args.dir}).json()
            if not res.get("ok"):
                print(f"error: {res.get('error', 'could not add part')}", file=sys.stderr)
                sys.exit(1)
            part = res["part"]
            print(f"added {part['id'][:8]}  {part['name']}  {part['root_dir']}")
            return
        if args.op == "link":
            # Each part's folder knows its own remote, so nothing is typed here. Every part is
            # reported, not just the linked ones: a part with no GitHub side is an ordinary
            # outcome, and silence about it would read as a failure.
            res = c.post(f"/api/projects/{pid}/parts/link-repos").json()
            if not res.get("ok"):
                print(f"error: {res.get('error', 'could not link parts')}", file=sys.stderr)
                sys.exit(1)
            for name, slug in sorted((res.get("linked") or {}).items()):
                print(f"linked    {name}  ->  {slug}")
            for name in sorted(res.get("already") or []):
                print(f"already   {name}")
            for name in sorted(res.get("no_remote") or []):
                print(f"no repo   {name}  (no GitHub remote — nothing to link)")
            for name in sorted(res.get("missing") or []):
                print(f"missing   {name}  (folder not found)", file=sys.stderr)
            if not any(res.get(k) for k in ("linked", "already", "no_remote", "missing")):
                print("(no parts)")
            return
        parts = c.get(f"/api/projects/{pid}/parts").json()["parts"]
        if args.op in ("rm", "default"):
            match = next((p for p in parts if p["id"] == args.name or p["name"] == args.name), None)
            if not match:
                print(f"no part named or id'd {args.name!r}", file=sys.stderr)
                sys.exit(1)
            if args.op == "rm":
                c.delete(f"/api/projects/{pid}/parts/{match['id']}")
                print(f"removed {match['name']}")
            else:
                c.patch(f"/api/projects/{pid}/parts/{match['id']}", json={"is_default": True})
                print(f"{match['name']} is now the default part")
            return
        if not parts:
            print("(no parts)")
        for p in parts:
            mark = "  (default)" if p.get("is_default") else ""
            print(f"{p['id'][:8]}  {p['name']}  {p['root_dir']}{mark}")


def cmd_integrations(args):
    require_server()
    pid = args.project or DEFAULT_PROJECT
    with _client() as c:
        if args.op == "scan":
            res = c.post(f"/api/projects/{pid}/integrations/scan", timeout=600).json()
        else:
            res = c.get(f"/api/projects/{pid}/integrations").json()
    if not res.get("ok"):
        print(f"error: {res.get('error', 'scan failed')}", file=sys.stderr)
        sys.exit(1)
    counts = res.get("counts") or {}
    print(", ".join(f"{k}: {v}" for k, v in counts.items()) if counts else "(no edges)")
    for e in res.get("edges", []):
        print(f"{e['kind']:<8} {e['state']:<16} {e['canonical']}")
    # The blind spots belong next to the map, not hidden: a seam can only be called unserved for
    # files the scan actually read.
    for s in res.get("skipped") or []:
        where = f"{s['part']}/{s['file']}" + (f":{s['line']}" if s.get("line") else "")
        print(f"not-read {s['reason']:<16} {where} — {s['detail']}")


def cmd_picture(args):
    """The business picture, read-only: each leg's status in the server's words, then its claims
    with their sources. A stale picture starts one reading on the server; this prints what is stored
    and says it is updating."""
    require_server()
    pid = args.project or DEFAULT_PROJECT
    op = getattr(args, "op", None)
    if op in ("answer", "forget"):
        key = getattr(args, "key", None) or ""
        words = " ".join(getattr(args, "words", None) or [])
        with _client() as c:
            if op == "answer":
                res = c.post(f"/api/projects/{pid}/picture/answers",
                             json={"key": key, "value": words, "where": "on the command line"}).json()
            else:
                res = c.delete(f"/api/projects/{pid}/picture/answers/{key}").json()
        if not res.get("ok"):
            print(f"error: {res.get('error', op + ' failed')}", file=sys.stderr)
            sys.exit(1)
        print(f"remembered {key}: {res['value']} ({res['source']})" if op == "answer"
              else f"forgot {key}")
        return
    with _client() as c:
        res = c.get(f"/api/projects/{pid}/picture").json()
    if not res.get("ok"):
        print(f"error: {res.get('error', 'could not read the picture')}", file=sys.stderr)
        sys.exit(1)
    if not res.get("has_repository"):
        print("(no repository — add one with `glyph parts add`)")
        return
    if res.get("updating"):
        print("updating… (sources changed; showing the last reading)")
    site = res.get("website") or {}
    if site.get("part"):
        print(f"website: {site['part']} — {site.get('source', '')}")
    by_leg: dict = {}
    sides = {"promise": "website", "capability": "product", "shipped": "record", "answer": "said",
             "requirement": "said", "audience": "web", "adjacent": "web"}
    for cl in res.get("claims") or []:
        by_leg.setdefault(sides.get(cl["side"], "website"), []).append(cl)
    for leg in ("website", "product", "record", "said", "web"):
        info = (res.get("legs") or {}).get(leg)
        if info is None:
            print(f"\n{leg}: not read yet")
            continue
        why = f" — {info['why']}" if info.get("why") else ""
        print(f"\n{leg}: {info['status']}{why}")
        for cl in by_leg.get(leg, []):
            # A claim IS its quote: the source's own words, never a sentence written about it.
            src = (cl.get("sources") or [{}])[0]
            print(f"  {cl['id']}  \u201c{src.get('quote', '')}\u201d  [{src.get('ref', '')}]")
            if cl.get("contested"):
                c = cl["contested"]
                print(f"      contested: {c.get('ref', '')} says \u201c{c.get('quote', '')}\u201d")
        n = (res.get("dropped") or {}).get(leg)
        if n:
            print(f"  ({n} proposed claims dropped: the quote was not in its source)")
    for q in res.get("open_questions") or []:
        opts = f" [{' / '.join(q['options'])}]" if q.get("options") else ""
        print(f"\nasked: {q['question']}{opts}\n  asked because: {q['decides']}"
              f"\n  answer with: glyph picture answer {q['key']} \"…\"")
def _utc_minute(stamp: str) -> str:
    """`2026-09-25T10:11:12Z` -> `2026-09-25 10:11 UTC` (the stored form is UTC ISO seconds)."""
    return f"{stamp[:10]} {stamp[11:16]} UTC" if len(stamp) >= 16 else stamp


def cmd_gaps(args):
    """What Glyph could not do on its own for this project — the gap list code writes."""
    require_server()
    pid = args.project or DEFAULT_PROJECT
    with _client() as c:
        res = c.get(f"/api/projects/{pid}/gaps",
                    params={"all": "true" if args.all else "false"}).json()
    if not res.get("ok"):
        print(f"error: {res.get('error', 'could not read the gap list')}", file=sys.stderr)
        sys.exit(1)
    rows = [("open", g) for g in res.get("open") or []]
    rows += [("resolved", g) for g in res.get("resolved") or []] if args.all else []
    if not rows:
        print("(no open gaps)" if not args.all else "(no gaps)")
    for state, g in rows:
        print(f"{state:<9} {g['sentence']}  (seen {g.get('times', 1)}×, "
              f"last {_utc_minute(str(g.get('last_seen') or ''))})")
        tail = [ln for ln in str(g.get("evidence") or "").splitlines() if ln.strip()]
        if tail:
            print(f"          {tail[-1].strip()}")


def _print_order(res: dict) -> None:
    for st in res.get("states") or []:
        at = ", ".join(st.get("parts_at_tip") or []) or "the base"
        why = st.get("reason") or (", ".join(st.get("failed") or []))
        print(f"state {st['k']}  {st['verdict']:<15} {at}" + (f" — {why}" if why else ""))
    plan = res.get("deploy_plan") or []
    if plan:
        print("deploy: " + " → ".join(" + ".join(g) for g in plan))


def cmd_system(args):
    """Start every repository of a project together for a test and print what each one did."""
    require_server()
    pid = args.project or DEFAULT_PROJECT
    with _client() as c:
        if args.op == "order" and getattr(args, "show", False):
            got = c.get(f"/api/projects/{pid}/whole/order").json()
            record = got.get("record")
            if not record:
                print("(no order check yet)")
                return
            print(f"{record.get('verdict', '')}  [{record.get('status', '')}, {record.get('at', '')}]")
            _print_order(record)
            return
        params = {"allow_live": "true"} if getattr(args, "allow_live", False) else None
        res = c.post(f"/api/projects/{pid}/whole/{args.op}", params=params, timeout=1900).json()
    if res.get("verdict"):
        print(res["verdict"])
    if not res.get("ok"):
        print(f"error: {res.get('error', 'the check failed')}", file=sys.stderr)
        sys.exit(1)
    for item in res.get("ignore") or []:
        print(f"{item['part']}: {item['said']}")
    if args.op == "order":
        _print_order(res)
        return
    if args.op == "seams":
        if res.get("system"):
            print(res["system"])
        for r in res.get("results") or []:
            print(f"{r['verdict']:<13} {r['seam']}  '{r['test']['name']}' ({r['test']['part']})"
                  + (f" — {r['reason']}" if r.get("reason") else ""))
        for u in res.get("untested") or []:
            print(f"untested      {u['instruction']}")
        for line in res.get("problems") or []:
            print(f"problem       {line}")
        return
    for p in res.get("parts") or []:
        states = ", ".join(f"{s['name']} {s['state']}" + (f" at {s['url']}" if s.get("url") else "")
                           for s in p.get("services") or [])
        print(f"{p['part']:<20} {p['state']:<10} {states}")
    for p in res.get("left_out") or []:
        print(f"left out  {p['part']} — {p['why']}")
    for line in res.get("problems") or []:
        print(f"problem   {line}")
    for g in res.get("gaps") or []:
        print(f"gap       {g}")


def cmd_orientation(args):
    """What a part's repository turned out to be — path prefixes, build dirs, own hosts — with the
    evidence each claim rests on. Reading and correcting it is scriptable, same reasoning that put
    `parts` and `integrations` here rather than behind UI_ONLY."""
    require_server()
    pid = args.project or DEFAULT_PROJECT
    with _client() as c:
        parts = c.get(f"/api/projects/{pid}/parts").json()["parts"]
        match = next((p for p in parts if p["id"] == args.part or p["name"] == args.part), None)
        if not match:
            print(f"no part named or id'd {args.part!r}", file=sys.stderr)
            sys.exit(1)
        if args.op == "set":
            path_prefixes = []
            for raw in args.prefix or []:
                files, _, prefix = raw.partition("=")
                path_prefixes.append({"files": files, "prefix": prefix})
            res = c.put(f"/api/projects/{pid}/parts/{match['id']}/orientation", json={
                "path_prefixes": path_prefixes,
                "build_dirs": args.build_dir or [],
                "own_hosts": args.own_host or [],
                "evidence": [{"path": p} for p in (args.evidence or [])],
                "note": args.note or "",
            }).json()
        else:
            res = c.get(f"/api/projects/{pid}/parts/{match['id']}/orientation").json()
    if not res.get("ok"):
        print(f"error: {res.get('error', 'could not read orientation')}", file=sys.stderr)
        sys.exit(1)
    o = res.get("orientation")
    if not o:
        print(f"(no orientation for {match['name']})")
        return
    stale = set(res.get("stale") or [])
    print(f"{match['name']}  source={o['source']}")
    for pp in o.get("path_prefixes") or []:
        print(f"  prefix     {pp.get('files')} -> {pp.get('prefix')}")
    for d in o.get("build_dirs") or []:
        print(f"  build-dir  {d}")
    for h in o.get("own_hosts") or []:
        print(f"  own-host   {h}")
    for e in o.get("evidence") or []:
        mark = "  (stale)" if e["path"] in stale else ""
        print(f"  evidence   {e['path']}{mark}")
    if o.get("note"):
        print(f"  note       {o['note']}")


def cmd_messages(args):
    require_server()
    with _client() as c:
        msgs = c.get(f"/api/sessions/{args.session}/messages").json()
        for m in msgs:
            print(f"[{m.get('role', '?')}] {m.get('content', '')}")


def cmd_compress(args):
    require_server()
    with _client() as c:
        res = c.post(f"/api/sessions/{args.session}/compress").json()
        if res.get("compressed"):
            print(f"compressed session {args.session[:8]}")
        else:
            print(f"nothing to compress in session {args.session[:8]}")


def cmd_deliver(args):
    """Show what a session's project has to deliver (git facts, per part), or push+PR one part."""
    require_server()
    with _client() as c:
        if args.part:
            res = c.post(f"/api/sessions/{args.session_id}/deliver",
                        json={"part": args.part, "open_issue": args.issue}).json()
            if not res.get("ok"):
                print(f"error: {res.get('error', 'could not deliver')}", file=sys.stderr)
                sys.exit(1)
            print(f"pushed {args.part!r} -> {res.get('pr_url')}")
            if res.get("issue_url"):
                print(f"issue: {res['issue_url']}")
            if res.get("issue_error"):
                print(f"issue not filed: {res['issue_error']}", file=sys.stderr)
            return
        res = c.get(f"/api/sessions/{args.session_id}/delivery").json()
        if not res.get("ok"):
            print(f"error: {res.get('error', 'could not read delivery status')}", file=sys.stderr)
            sys.exit(1)
        parts = res.get("parts", [])
        if not parts:
            print("(no parts)")
        for p in parts:
            name = p["part"] or "(root)"
            if not p["examined"]:
                print(f"{name:<20} not examined — {p['reason']}")
            elif p["deliverable"]:
                pr = p.get("pr") or {}
                note = f"  PR open: {pr['url']}" if pr.get("exists") else ""
                print(f"{name:<20} branch={p['branch']}  ahead={p['ahead']}  "
                     f"dirty={p['dirty']}{note}")
            else:
                print(f"{name:<20} nothing to deliver — {p['reason']}")
        order = res.get("order")
        if order:
            plan = " → ".join(" + ".join(g) for g in order.get("deploy_plan") or [])
            print(f"order ({order.get('status', '')}): {order.get('verdict', '')}"
                  + (f"  [{plan}]" if plan else ""))


def cmd_memory(args):
    require_server()
    pid = args.project or DEFAULT_PROJECT
    with _client() as c:
        if args.op in ("on", "off"):
            res = c.put(f"/api/projects/{pid}/memory", json={"enabled": args.op == "on"}).json()
            print(f"project memory {'on' if res.get('memory_enabled') else 'off'}")
        elif args.op == "delete":
            c.request("DELETE", "/api/memory",
                      json={"fact": args.fact, "tier": args.tier, "project_id": pid})
            print(f"deleted [{args.tier}] memory fact")
        else:  # list
            data = c.get("/api/knowledge", params={"project_id": pid}).json()
            if not data.get("memory_enabled", True):
                print("(project memory is off — its facts are not used)")
            for tier in ("global", "project"):
                for fact in data["memory"].get(tier, []):
                    print(f"[{tier}] {fact}")


def cmd_settings_set(args):
    require_server()
    with _client() as c:
        cur = c.get("/api/settings").json()
        body = {
            "base_url": cur["base_url"],
            "model": cur["model"],
            "api_key": cur.get("api_key", ""),
            # The model servers as GET shows them (no keys — a row without one keeps its stored key).
            # None from an older server = leave them alone.
            "model_servers": cur.get("model_servers"),
            # …and which list that was: a list changed between this GET and the PUT (the inline
            # CLI's /servers, the Settings page) is refused, never overwritten with this copy.
            "model_servers_version": cur.get("model_servers_version"),
            "utility_model": cur.get("utility_model", ""),
            "categories": cur.get("categories", []),
            "approve_risky": cur.get("approve_risky", False),
            "browser_vision": cur.get("browser_vision", False),
            "searxng_url": cur.get("searxng_url", "http://localhost:8888"),
            # The search layer. Brave's key comes back masked, and sending the mask keeps it.
            "search_provider": cur.get("search_provider", "browser"),
            "search_browser_url": cur.get("search_browser_url", "http://localhost:8890"),
            "brave_api_key": cur.get("brave_api_key", ""),
            # Same trap, same fix: an unrelated save (even `--vision` alone) used to switch image
            # generation off.
            "image_gen_enabled": cur.get("image_gen_enabled", False),
            # None from a server older than video: the field is omitted in effect, and kept there.
            "video_gen_enabled": cur.get("video_gen_enabled"),
            "model_routing": cur.get("model_routing", True),
            "self_improve": cur.get("self_improve", True),
            # Every remaining field of `SettingsBody`: this
            # body is built from scratch rather than patched onto the current settings, so ANY
            # field missing here is silently reset to the API model's own default on every save,
            # not just left alone. `godot_backend` was the one that got reported (a CLI settings
            # change was blowing a user's "fennara"/"cli" choice back to "both"); the rest were
            # found by diffing this dict against `SettingsBody` field-by-field.
            "execution_model": cur.get("execution_model", ""),
            "decomposition_model": cur.get("decomposition_model", ""),
            "verification_model": cur.get("verification_model", ""),
            "escalation_model": cur.get("escalation_model", ""),
            "single_model": cur.get("single_model", False),
            "godot_backend": cur.get("godot_backend", "both"),
            "godot_editor_autorestart": cur.get("godot_editor_autorestart", True),
            "workspace": cur.get("workspace", ""),
            "verify_before_done": cur.get("verify_before_done", False),
            "skill_archive_days": cur.get("skill_archive_days", 7),
            "max_steps": cur.get("max_steps", 0),
            "auto_decompose": cur.get("auto_decompose", True),
            "loop_nudge": cur.get("loop_nudge", 3),
            "loop_stop": cur.get("loop_stop", 5),
            "ui_theme": cur.get("ui_theme", "tokyo-night"),
            "ui_motion": cur.get("ui_motion", "full"),
        }
        if args.base_url is not None:
            body["base_url"] = args.base_url
            # The servers decide when they are sent, so the primary must move with --base-url.
            if body["model_servers"]:
                body["model_servers"] = [{**body["model_servers"][0], "base_url": args.base_url},
                                         *body["model_servers"][1:]]
        if args.model is not None:
            body["model"] = args.model
        if args.utility_model is not None:
            body["utility_model"] = args.utility_model
        if args.searxng_url is not None:
            body["searxng_url"] = args.searxng_url
        if args.vision is not None:
            body["browser_vision"] = args.vision
        if args.routing is not None:
            body["model_routing"] = args.routing
        if args.self_improve is not None:
            body["self_improve"] = args.self_improve
        if args.approve_risky is not None:
            body["approve_risky"] = args.approve_risky
        if getattr(args, "skill_archive_days", None) is not None:
            body["skill_archive_days"] = max(0, args.skill_archive_days)
        c.put("/api/settings", json=body)
        print("settings updated")


def cmd_search(args):
    require_server()
    with _client() as c:
        for hit in c.get("/api/search", params={"q": " ".join(args.query)}).json():
            print(f"{hit['session_id'][:8]}  {hit['title']}: {hit['snippet']}")


def cmd_cron(args):
    require_server()
    pid = args.project or DEFAULT_PROJECT
    with _client() as c:
        if args.op == "add":
            # the task text spans both positionals (cron_id is unused for 'add')
            task = " ".join(([args.cron_id] if args.cron_id else []) + (args.task or []))
            when = (getattr(args, "when", None) or "").strip()
            if when:
                # The words are parsed on the server, in code — the same parse as the panel's.
                resp = c.post("/api/crons", json={"project_id": pid, "task_text": task, "words": when,
                                                  "work": getattr(args, "work", None) or "task"})
                res = resp.json()
                if resp.status_code != 200 or "id" not in res:
                    print(f"error: {res.get('error', 'not created')}", file=sys.stderr)
                    sys.exit(1)
                print(f"created cron {res['id'][:8]}: {res.get('describe', '')}")
                for n in res.get("next_runs") or []:
                    print(f"  next: {n}")
                return
            res = c.post("/api/crons", json={"project_id": pid, "task_text": task,
                                             "interval_seconds": args.every}).json()
            print(f"created cron {res['id'][:8]}")
        elif args.op == "run":
            res = c.post(f"/api/crons/{args.cron_id}/run").json()
            if not res.get("ok"):
                print(f"error: {res.get('error', 'not run')}", file=sys.stderr)
                sys.exit(1)
            print(f"running cron {args.cron_id[:8]} in session {res['session_id'][:8]}")
        elif args.op == "delete":
            c.delete(f"/api/crons/{args.cron_id}")
            print(f"deleted cron {args.cron_id[:8]}")
        elif args.op in ("on", "off"):
            enabled = args.op == "on"
            c.patch(f"/api/crons/{args.cron_id}", json={"enabled": enabled})
            print(f"{'enabled' if enabled else 'disabled'} cron {args.cron_id[:8]}")
        else:  # list
            for cr in c.get("/api/crons", params={"project_id": pid}).json():
                state = "on" if cr["enabled"] else "off"
                when = (f"\"{cr['words']}\" — {cr.get('describe', '')}" if cr.get("words")
                        else f"every {cr['interval_seconds']}s")
                work = f" [{cr['work']}]" if cr.get("work") and cr["work"] != "task" else ""
                print(f"{cr['id'][:8]}  [{state}] {when}{work}  {cr['task_text']}")


def cmd_settings(_args):
    require_server()
    with _client() as c:
        s = c.get("/api/settings").json()
        print(f"base_url:  {s['base_url']}")
        for srv in (s.get("model_servers") or [])[1:]:
            print(f"server:    {srv['id']} {srv['base_url']} (parallel {srv['parallel']})")
        print(f"model:     {s['model']}")
        print(f"utility:   {s.get('utility_model') or '(same as model)'}")
        cats = ", ".join(f"{cat['name']}→{cat['model']}" for cat in s.get("categories", []))
        print(f"categories: {cats or '(none)'}")


def cmd_settings_dispatch(args):
    if getattr(args, "op", None) == "set":
        cmd_settings_set(args)
    else:
        cmd_settings(args)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="glyph", description="Glyph CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    sa = sub.add_parser("app", aliases=["open"],
                        help="start Glyph (if needed) and open it in its own desktop window")
    sa.add_argument("--browser", action="store_true",
                    help="open in your web browser instead of the native desktop window")
    sa.add_argument("--background", action="store_true",
                    help="start the server in the background and open in your browser")
    sa.add_argument("--window", action="store_true",
                    help="open in a chromeless browser window (--app=) instead of the native webview")
    sa.set_defaults(func=cmd_app)
    sub.add_parser("install-app",
                   help="install a native Glyph.app (macOS) or .desktop shortcut (Linux)").set_defaults(func=cmd_install_app)
    sub.add_parser("status", help="show what is running (gateway, search, dev server)").set_defaults(func=cmd_status)
    sub.add_parser("serve", help="run the backend server").set_defaults(func=cmd_serve)
    sp = sub.add_parser("stop", help="stop the gateway (frees the port)")
    sp.add_argument("--all", action="store_true",
                    help="also stop the search container and the frontend dev server")
    sp.set_defaults(func=cmd_stop)

    sp = sub.add_parser("projects", help="list or create projects")
    sp.add_argument("new", nargs="?", help="literal 'new' to create")
    sp.add_argument("name", nargs="*", help="project name (with 'new')")
    sp.set_defaults(func=cmd_projects)

    ss = sub.add_parser("sessions", help="list or create sessions")
    ss.add_argument("new", nargs="?")
    ss.add_argument("title", nargs="*")
    ss.add_argument("--project")
    ss.add_argument("--part", help="name or id of the repository this session works in")
    ss.set_defaults(func=cmd_sessions)

    st = sub.add_parser("task", help="enqueue a task and stream it")
    st.add_argument("session")
    st.add_argument("text", nargs="+")
    st.set_defaults(func=cmd_task)

    sc = sub.add_parser("chat", help="interactive streaming chat")
    sc.add_argument("--project")
    sc.add_argument("--session")
    sc.set_defaults(func=cmd_chat)

    sub.add_parser("queue", help="show the queue").set_defaults(func=cmd_queue)

    sk = sub.add_parser("knowledge", help="list skills + memory")
    sk.add_argument("--project")
    sk.set_defaults(func=cmd_knowledge)

    tp = sub.add_parser("tools", help="list / enable / disable tools")
    tp.add_argument("op", nargs="?", choices=["enable", "disable"])
    tp.add_argument("name", nargs="?")
    tp.add_argument("--project", default=DEFAULT_PROJECT)
    tp.set_defaults(func=cmd_tools)

    skl = sub.add_parser("skill", help="enable / disable a skill by name")
    skl.add_argument("op", choices=["enable", "disable"])
    skl.add_argument("name")
    skl.add_argument("--project", default=DEFAULT_PROJECT)
    skl.set_defaults(func=cmd_skill)

    se = sub.add_parser("search", help="search across sessions")
    se.add_argument("query", nargs="+")
    se.set_defaults(func=cmd_search)

    dk = sub.add_parser("desk", help="show or set a repository's issue desk (off / investigate / fix)")
    dk.add_argument("slug")
    dk.add_argument("--mode", choices=["off", "investigate", "fix", "autopilot"])
    dk.add_argument("--scope", choices=["all", "new"])
    dk.add_argument("--branch")
    dk.add_argument("--project")
    dk.set_defaults(func=cmd_desk)

    dh = sub.add_parser("desk-hunts", help="Glyph's own bug hunts on a repository")
    dh.add_argument("slug")
    dh.set_defaults(func=cmd_desk_hunts)

    dst = sub.add_parser("desk-status", help="what the issue desk saw and does for a project")
    dst.add_argument("project_id")
    dst.set_defaults(func=cmd_desk_status)

    dhi = sub.add_parser("desk-history", help="everything the issue desk found, fixed and merged for a project")
    dhi.add_argument("project_id")
    dhi.add_argument("--limit", type=int, default=100)
    dhi.set_defaults(func=cmd_desk_history)

    db_ = sub.add_parser("desk-branches", help="list a repository's branches for the issue desk, or create one")
    db_.add_argument("slug")
    db_.add_argument("--create", metavar="NAME", help="create this branch on GitHub from the default branch")
    db_.set_defaults(func=cmd_desk_branches)

    ghp = sub.add_parser("github", help="GitHub connections: status / connect / disconnect")
    ghp.add_argument("op", choices=["status", "connect", "disconnect"])
    ghp.add_argument("owner", nargs="?", help="the organisation or account (connect, disconnect)")
    ghp.add_argument("--app-id", dest="app_id", type=int, help="connect: an app made by hand")
    ghp.add_argument("--key-file", dest="key_file", help="connect: that app's private key (.pem)")
    ghp.set_defaults(func=cmd_github)

    dp = sub.add_parser("deploy", help="the project's beta deploy for the issue desk")
    dp.add_argument("op", choices=["list", "candidates", "confirm", "remove", "accounts", "make-accounts"])
    dp.add_argument("project_id")
    dp.add_argument("rest", nargs="*", help="confirm: <folder> <command> <https url>; remove: <id>")
    dp.add_argument("--parts", help="confirm: the parts it covers, comma-separated")
    dp.set_defaults(func=cmd_deploy)

    pr = sub.add_parser("project", help="modify a project (role, worker / tester model)")
    pr.add_argument("op", choices=["role", "worker", "tester"])
    pr.add_argument("project_id")
    pr.add_argument("value", nargs="*")
    pr.set_defaults(func=cmd_project)

    sn = sub.add_parser("session", help="pin / rename / category / stop / delete a session")
    sn.add_argument("op", choices=["pin", "unpin", "rename", "category", "model", "stop", "delete"])
    sn.add_argument("session_id")
    sn.add_argument("value", nargs="*")
    sn.set_defaults(func=cmd_session)

    sv = sub.add_parser("vars", help="list / set / delete project variables")
    sv.add_argument("op", nargs="?", choices=["set", "delete"])
    sv.add_argument("key", nargs="?")
    sv.add_argument("value", nargs="?", default="")
    sv.add_argument("--secret", action="store_true", help="store as a secret (with 'set')")
    sv.add_argument("--project")
    sv.set_defaults(func=cmd_vars)

    pt = sub.add_parser("parts", help="list / add / remove / default / link a project's repositories")
    pt.add_argument("op", nargs="?", choices=["add", "rm", "default", "link"])
    pt.add_argument("name", nargs="?", help="part name (with 'add') or name/id (with 'rm'/'default')")
    pt.add_argument("dir", nargs="?", help="repository directory (with 'add')")
    pt.add_argument("--project")
    pt.set_defaults(func=cmd_parts)

    ig = sub.add_parser("integrations", help="show / run a cross-repo integration scan")
    ig.add_argument("op", nargs="?", choices=["scan"])
    ig.add_argument("--project")
    ig.set_defaults(func=cmd_integrations)

    pic = sub.add_parser("picture", help="the business picture, each claim with its source")
    pic.add_argument("op", nargs="?", choices=["answer", "forget"])
    pic.add_argument("key", nargs="?", help="the question's key (with 'answer'/'forget')")
    pic.add_argument("words", nargs="*", help="your answer (with 'answer')")
    pic.add_argument("--project")
    pic.set_defaults(func=cmd_picture)
    gp = sub.add_parser("gaps", help="what Glyph could not do on its own for this project")
    gp.add_argument("--all", action="store_true", help="include resolved gaps")
    gp.add_argument("--project")
    gp.set_defaults(func=cmd_gaps)

    sy = sub.add_parser("system", help="start every repository together for a test")
    sy.add_argument("op", choices=["check", "seams", "order"])
    sy.add_argument("--show", action="store_true", help="with 'order': the last check, not a new one")
    sy.add_argument("--allow-live", action="store_true",
                    help="yes: test runs of this project may start its services in your checkouts "
                         "(remembered)")
    sy.add_argument("--project")
    sy.set_defaults(func=cmd_system)

    ort = sub.add_parser("orientation",
                         help="show / correct a part's orientation (path prefixes, build dirs, own hosts)")
    ort.add_argument("op", nargs="?", choices=["set"])
    ort.add_argument("--part", required=True, help="part name or id")
    ort.add_argument("--project")
    ort.add_argument("--prefix", action="append", metavar="GLOB=PREFIX",
                     help="a path glob and the prefix its framework serves it under "
                          "(with 'set', repeatable)")
    ort.add_argument("--build-dir", action="append", metavar="DIR",
                     help="a directory holding build output, not source (with 'set', repeatable)")
    ort.add_argument("--own-host", action="append", metavar="HOST",
                     help="a host belonging to this solution (with 'set', repeatable)")
    ort.add_argument("--evidence", action="append", metavar="PATH",
                     help="a part-relative file a claim rests on — the server hashes it "
                          "(with 'set', repeatable)")
    ort.add_argument("--note", default="", help="free-text note (with 'set')")
    ort.set_defaults(func=cmd_orientation)

    msg = sub.add_parser("messages", help="print a session's message history")
    msg.add_argument("session")
    msg.set_defaults(func=cmd_messages)

    cmp = sub.add_parser("compress", help="compress a session's context")
    cmp.add_argument("session")
    cmp.set_defaults(func=cmd_compress)

    dl = sub.add_parser("deliver", help="show a session's delivery status, or push+PR one part")
    dl.add_argument("session_id")
    dl.add_argument("part", nargs="?", help="deliver this part (name) — omit to just show status")
    dl.add_argument("--issue", action="store_true", help="also open a GitHub issue first")
    dl.set_defaults(func=cmd_deliver)

    mem = sub.add_parser("memory", help="list / delete memory facts, or switch project memory on/off")
    mem.add_argument("op", nargs="?", choices=["delete", "on", "off"])
    mem.add_argument("fact", nargs="?")
    mem.add_argument("--tier", default="project", choices=["global", "project"])
    mem.add_argument("--project")
    mem.set_defaults(func=cmd_memory)

    scr = sub.add_parser("cron", help="list / add / toggle / delete cronjobs")
    scr.add_argument("op", nargs="?", choices=["add", "delete", "on", "off", "run"])
    scr.add_argument("cron_id", nargs="?")
    scr.add_argument("task", nargs="*", help="task text (with 'add')")
    scr.add_argument("--every", type=int, help="interval in seconds (with 'add')")
    scr.add_argument("--when", help="when, in your own words (with 'add'), e.g. \"every Monday morning\"")
    scr.add_argument("--work", choices=["task"], default="task",
                     help="what each run does (with 'add' and --when)")
    scr.add_argument("--project")
    scr.set_defaults(func=cmd_cron)

    sset = sub.add_parser("settings", help="show or set LLM settings")
    sset.add_argument("op", nargs="?", choices=["set"])
    sset.add_argument("--base-url", dest="base_url")
    sset.add_argument("--model")
    sset.add_argument("--utility-model", dest="utility_model")
    sset.add_argument("--searxng-url", dest="searxng_url")
    sset.add_argument("--vision", dest="vision", action="store_true", default=None)
    sset.add_argument("--no-vision", dest="vision", action="store_false", default=None)
    sset.add_argument("--routing", dest="routing", action="store_true", default=None)
    sset.add_argument("--no-routing", dest="routing", action="store_false", default=None)
    sset.add_argument("--self-improve", dest="self_improve", action="store_true", default=None)
    sset.add_argument("--no-self-improve", dest="self_improve", action="store_false", default=None)
    sset.add_argument("--approve-risky", dest="approve_risky", action="store_true", default=None)
    sset.add_argument("--no-approve-risky", dest="approve_risky", action="store_false", default=None)
    sset.add_argument("--skill-archive-days", dest="skill_archive_days", type=int, metavar="N",
                      help="archive learned skills unused for N days (0 = never)")
    sset.set_defaults(func=cmd_settings_dispatch)
    return p


# The inline session's own flags: `glyph -p Website` opens the session, not a subcommand.
_SESSION_FLAGS = ("-p", "--project", "--resume", "--theme")


def _opens_session(argv: list[str]) -> bool:
    if not argv:
        return True
    first = argv[0]
    return first in _SESSION_FLAGS or first.startswith(
        ("--project=", "--resume=", "--theme=")) or (first.startswith("-p") and first != "-p" and
                                                     not first.startswith("--"))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if _opens_session(argv):
        # asyncio, httpx and prompt_toolkit are imported after the header has painted
        from glyph.cli_session import app as session_app

        sys.exit(session_app.main(argv))
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
