"""FastAPI server (M3).

- A single Engine drains a global task queue (one employee, one task at a time).
- Tasks are created via REST (POST .../tasks) and run by the engine's worker.
- The WebSocket is broadcast-only: it streams live events to every connected UI,
  each tagged with session_id so the client routes them to the right session.
- REST manages projects, sessions, per-project knowledge, and history.
"""
from __future__ import annotations

import asyncio
import traceback
from collections import Counter, defaultdict
import copy
from datetime import datetime, timezone
import json
import os
import re
import secrets
import shutil
import sys
import subprocess
import time
import uuid
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict as _dc_asdict, dataclass

# `python -m glyph.server` (the desktop app, the README's dev command) runs this file as `__main__`.
# Anything that then imports `glyph.server` must get THIS module, not a second copy whose lifespan
# never ran. Plugin packages never import it at all (they are handed it: packages.bind_host below);
# this is the defence in depth for everything else.
if __name__ == "__main__":
    sys.modules.setdefault("glyph.server", sys.modules[__name__])

from fastapi import FastAPI, File, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from typing import Literal
from pydantic import BaseModel, Field

from glyph import config, model_servers, plugins
from glyph.live import REGISTRY as _live_view
from glyph.plugins import packages as plugin_packages
plugin_packages.bind_host(sys.modules[__name__])   # the packages' host: the module that is RUNNING
# Godot's host glue, called THROUGH the module attribute (never `from … import _name`), so a
# test's patch of the package reaches every caller here.
from glyph.plugins.godot import editor as _godot_editor, provisioning as _godot_prov
from glyph.key_mask import KEY_MASK as _KEY_MASK, masked as _masked, unmasked as _unmasked
from glyph.agent.approval import ApprovalManager
from glyph.github import coauthor as _coauthor
from glyph.phone.push import PushGate, fan_out as push_fan_out, payload_for
from glyph.agent.engine import Engine
from glyph.agent.llm import OllamaClient
from glyph.agent.offclock import bounded
from glyph.agent.processes import ProcessManager
from glyph.agent.scheduler import Scheduler
from glyph.knowledge.rhythm import local_tz
from glyph.documents.embed import Embedder
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.base import ToolRegistry
from glyph.tools.browser import BrowserTool
from glyph.tools.github import GithubTool
from glyph.tools.learn import LearnTool
from glyph.tools.checklist import ChecklistTool
from glyph.tools.preview import PreviewTool
from glyph.tools.product_check import ProductCheckTool
from glyph.tools.release_gap import ReleaseGapTool
from glyph.tools.business_picture import BusinessPictureTool
from glyph.tools.remember import RememberTool
from glyph.tools.search import SearchTool
from glyph.tools.shell import ShellTool

DEFAULT_PROJECT = "default"
_SESSION_ID_RE = re.compile(r"[A-Za-z0-9_-]+")

hub = None  # set below after Hub is defined
engine = None
scheduler = None
mcp_manager = None  # set in lifespan; injected into build_registry (never imported into the engine)
mcp_oauth = None  # McpOAuthFlows: bridges the SDK OAuth handlers to the /connect + /callback routes
computer_controller = None  # glyph.plugins.computer.control.Controller — built by the computer package's lifecycle.startup; injected into build_registry
computer_setup = None  # glyph.plugins.computer.setup.DriverSetup — built by the computer package's lifecycle.startup; reached only by the Install button
_embedder = Embedder()


def verifier_available() -> bool:
    """Whether a verifier object is constructed for a run at all.

    Deliberately NOT tied to `verify_before_done`. That setting is the CHAT COMPOSER's default for
    the per-message Verify toggle; it used to do double duty and also gate this, so switching it off
    to ask a question silently stripped the verifier from DISPATCHED runs — improve fix runs, plan
    leaves and github runs — which ask for verification explicitly via `WorkItem.verify`. Those runs
    decide for themselves; this only says the machinery exists.
    """
    return True


async def _check_git_at_boot(db) -> None:
    """Whether the `git` Glyph runs works; when it does not, use one that does for Glyph's own
    processes and leave one Inbox notice saying what failed and what to change (toolchain.py).
    Bookkeeping at boot: a failure here is printed and never stops the server."""
    from glyph import toolchain
    # tmux too: the dev servers a project runs live in it (26/9: an Intel-only tmux, dead on macOS
    # 27, and no word of it). A tool that is simply not installed is not this check's business.
    for name in ("git", "tmux"):
        try:
            found = await asyncio.to_thread(toolchain.check_tool, name)
            if found.ok or (not found.first and name != "git"):
                continue
            toolchain.use_working_git(found, os.path.join(config.GLYPH_HOME, "toolchain-bin"), name)
            title, body = toolchain.notice_title(name), toolchain.notice_body(found, name)
            print(f"Glyph: {title}. {body}")
            # One notice until it is read: a restart with the same broken PATH must not pile them up.
            if not any(n.get("title") == title and not n.get("read")
                       for n in await db.list_notifications(limit=200)):
                await db.add_notification(uuid.uuid4().hex, None, "error", title, body,
                                          source="system")
        except Exception as exc:                              # noqa: BLE001
            print(f"Glyph: the {name} check at boot failed: {exc}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    global engine, scheduler, mcp_manager, mcp_oauth
    # Popped before anything can start a subprocess (dev-env adoption below runs tmux): see the
    # key handling further down for why a key must never stay in this environment.
    _env_keys = os.environ.pop("GLYPH_API_KEYS", None)
    db = await Database.connect(config.DB_PATH)
    if not await db.get_project(DEFAULT_PROJECT):
        await db.create_project(DEFAULT_PROJECT, "Default")
    # The git every git question below runs — checked before any of them asks (toolchain.py).
    await _check_git_at_boot(db)
    process_manager = ProcessManager(db, hub.broadcast)
    try:
        # Re-adopt any local processes that survived a crash/hard close (by GLYPH_RUN mark)
        # before sweeping stale DB rows, so nothing Glyph started becomes invisible on reopen.
        await process_manager.adopt_survivors()
    except Exception as exc:
        print(f"Glyph: process survivor adoption skipped: {exc}")
        await db.mark_orphan_processes_exited()
    await db.mark_orphan_sessions_stopped()  # and so is any session still claiming to run
    # ...and so is any sub-agent. The run tail only ever settles the session it is ending, so a
    # delegation stranded by a crash has no path to it — its session is finished and no future tail
    # will name it. 29 such rows existed, each reading "working…" for ever.
    await db.settle_orphan_delegations()
    # ...and so is any proposal still reading "Fixing…". Left alone it offers only Dismiss — throw
    # the work away — and blocks Merge and Open PR for every OTHER proposal on the board too.
    from glyph.improve.recover import (project_roots, recover_set_aside_work,
                                       release_stuck_fixes)
    for _proj in await db.list_projects():
        _pid = str(_proj.get("id") or "")
        try:
            release_stuck_fixes(project_dir(_pid))
            # ...and the person's OWN uncommitted work, if a fix set it aside and was then KILLED
            # before it could give it back. Nothing alive is ever coming back for that stash, and a
            # stash nobody is told about is a stash nobody recovers — which is the same loss, one
            # step later. Restored where it can be, named in a notification either way.
            await recover_set_aside_work(db, _pid, await project_roots(db, _proj),
                                         run_command=_run_command, project_dir=project_dir(_pid))
        except Exception:            # one unreadable project must not stop the server starting
            pass
    # tmux-owned dev environments deliberately outlive us; re-adopt them so nothing is invisible.
    try:
        from glyph.devenv.runner import adopt_sessions
        if shutil.which("tmux"):
            await adopt_sessions(db, run_command=_run_command)
    except Exception as exc:
        print(f"Glyph: dev-environment adoption skipped: {exc}")
    saved = await db.get_settings()
    for k in ("base_url", "model", "api_key", "utility_model",
               "execution_model", "decomposition_model", "verification_model", "escalation_model"):
        if f"llm_{k}" in saved:
            LLM_SETTINGS[k] = saved[f"llm_{k}"]
    # the engine reads the execution model from config; keep it in sync with the saved setting
    config.EXECUTION_MODEL = LLM_SETTINGS["execution_model"]
    if "llm_single_model" in saved:
        LLM_SETTINGS["single_model"] = saved["llm_single_model"] == "1"
    if "llm_worker_reasoning_effort" in saved:
        from glyph.agent.effort import normalize_effort
        LLM_SETTINGS["worker_reasoning_effort"] = normalize_effort(saved["llm_worker_reasoning_effort"])
    if "llm_role_reasoning_effort" in saved:
        from glyph.agent.effort import normalize_role_efforts
        try:
            LLM_SETTINGS["role_reasoning_effort"] = normalize_role_efforts(
                json.loads(saved["llm_role_reasoning_effort"])
            )
        except (json.JSONDecodeError, TypeError):
            pass
    # Keep legacy worker_reasoning_effort and role_reasoning_effort["execution"] in sync.
    if LLM_SETTINGS["role_reasoning_effort"].get("execution"):
        LLM_SETTINGS["worker_reasoning_effort"] = LLM_SETTINGS["role_reasoning_effort"]["execution"]
    elif LLM_SETTINGS["worker_reasoning_effort"]:
        LLM_SETTINGS["role_reasoning_effort"]["execution"] = LLM_SETTINGS["worker_reasoning_effort"]
    if "llm_model_servers" in saved:
        try:
            LLM_SETTINGS["model_servers"] = model_servers.stored_rows(
                model_servers.normalize(json.loads(saved["llm_model_servers"]) or []))
        except (json.JSONDecodeError, TypeError):
            pass
    if "llm_router_node_hints" in saved:
        try:
            from glyph import router_control as _rc
            _rc.load_node_hints(json.loads(saved["llm_router_node_hints"]))
        except (json.JSONDecodeError, TypeError):
            pass
    # Keys from the environment, for a benchmark's scratch instance only: used by this process, never
    # written (`put_settings` stores them as "" through model_servers.persistable). The variable is
    # POPPED at the top of lifespan, before any subprocess — every shell, dev server and MCP server inherits this environment, and a
    # key left in it is a key `env` prints into a tool result. On any other install it is ignored,
    # so a stray variable can neither replace a stored key nor get it blanked on the next save.
    if os.environ.get("GLYPH_BENCH_SCRATCH") == "1":
        model_servers.apply_env_keys(LLM_SETTINGS, model_servers.env_keys(_env_keys))
    else:
        model_servers.apply_env_keys(LLM_SETTINGS, {})
        if _env_keys:
            print("Glyph: GLYPH_API_KEYS ignored — it is honoured only in a benchmark scratch "
                  "(GLYPH_BENCH_SCRATCH=1)")
    del _env_keys
    if "llm_github_poll_seconds" in saved:
        LLM_SETTINGS["github_poll_seconds"] = int(saved["llm_github_poll_seconds"])
    if "llm_categories" in saved:
        try:
            LLM_SETTINGS["categories"] = json.loads(saved["llm_categories"])
        except json.JSONDecodeError:
            pass
    if "llm_mcp_servers" in saved:
        try:
            LLM_SETTINGS["mcp_servers"] = json.loads(saved["llm_mcp_servers"])
        except json.JSONDecodeError:
            pass
    if "llm_mcp_trust_overrides" in saved:
        try:
            LLM_SETTINGS["mcp_trust_overrides"] = json.loads(saved["llm_mcp_trust_overrides"])
        except json.JSONDecodeError:
            pass
    if "llm_mcp_pin_overrides" in saved:
        try:
            LLM_SETTINGS["mcp_pin_overrides"] = json.loads(saved["llm_mcp_pin_overrides"])
        except json.JSONDecodeError:
            pass
    if "llm_approve_risky" in saved:
        LLM_SETTINGS["approve_risky"] = saved["llm_approve_risky"] == "1"
    if "llm_browser_vision" in saved:
        LLM_SETTINGS["browser_vision"] = saved["llm_browser_vision"] == "1"
    if "llm_searxng_url" in saved:
        LLM_SETTINGS["searxng_url"] = saved["llm_searxng_url"]
    for _key in ("search_provider", "search_browser_url", "brave_api_key"):
        if f"llm_{_key}" in saved:
            LLM_SETTINGS[_key] = saved[f"llm_{_key}"]
    for _n, _section in plugin_packages.sections():
        _section.load(saved, LLM_SETTINGS)
    # Known context windows, PER MODEL — set by hand or learned from a provider's overflow error.
    # Per model matters: a global pin silently follows you to the next model and lies about it.
    await load_context_windows(saved, db)
    if "llm_workspace" in saved:
        LLM_SETTINGS["workspace"] = saved["llm_workspace"] or config.DEFAULT_WORKSPACE
    if "llm_model_routing" in saved:
        LLM_SETTINGS["model_routing"] = saved["llm_model_routing"] == "1"
    if "llm_self_improve" in saved:
        LLM_SETTINGS["self_improve"] = saved["llm_self_improve"] == "1"
    if "llm_verify_before_done" in saved:
        LLM_SETTINGS["verify_before_done"] = saved["llm_verify_before_done"] == "1"
    if "llm_skill_archive_days" in saved:
        try:
            LLM_SETTINGS["skill_archive_days"] = int(saved["llm_skill_archive_days"])
        except (TypeError, ValueError):
            pass
    if "llm_max_steps" in saved:
        try:
            LLM_SETTINGS["max_steps"] = int(saved["llm_max_steps"])
        except (TypeError, ValueError):
            pass
    if "llm_network_access" in saved:
        LLM_SETTINGS["network_access"] = saved["llm_network_access"] == "1"
    if "llm_auto_decompose" in saved:
        LLM_SETTINGS["auto_decompose"] = saved["llm_auto_decompose"] == "1"
    if "llm_stop_containers_on_quit" in saved:
        LLM_SETTINGS["stop_containers_on_quit"] = saved["llm_stop_containers_on_quit"] == "1"
    if "llm_loop_nudge" in saved:
        try:
            LLM_SETTINGS["loop_nudge"] = int(saved["llm_loop_nudge"])
        except (TypeError, ValueError):
            pass
    if "llm_loop_stop" in saved:
        try:
            LLM_SETTINGS["loop_stop"] = int(saved["llm_loop_stop"])
        except (TypeError, ValueError):
            pass
    if "llm_ui_theme" in saved:
        LLM_SETTINGS["ui_theme"] = saved["llm_ui_theme"] or "tokyo-night"
    if "llm_ui_motion" in saved and saved["llm_ui_motion"] in ("full", "reduced", "off"):
        LLM_SETTINGS["ui_motion"] = saved["llm_ui_motion"]
    if "llm_auth_username" in saved:
        LLM_SETTINGS["auth_username"] = saved["llm_auth_username"]
    if "llm_auth_password_hash" in saved:
        LLM_SETTINGS["auth_password_hash"] = saved["llm_auth_password_hash"]
    if "llm_github_bot_token" in saved:
        LLM_SETTINGS["github_bot_token"] = saved["llm_github_bot_token"]
    if "llm_github_bot_login" in saved:
        LLM_SETTINGS["github_bot_login"] = saved["llm_github_bot_login"]
    if "llm_github_bot_id" in saved:
        LLM_SETTINGS["github_bot_id"] = saved["llm_github_bot_id"]
    if saved.get("llm_github_apps"):
        try:
            got = json.loads(saved["llm_github_apps"])
            LLM_SETTINGS["github_apps"] = got if isinstance(got, dict) else {}
        except ValueError:
            LLM_SETTINGS["github_apps"] = {}
    _apply_bot_identity()
    apply_loop_config()  # clamp + write config.* from saved (or default) values
    for row in await db.list_session_tokens():
        _SESSIONS[row["token"]] = row["exp"]
    # Restore per-model context calibration factors learned in prior sessions.
    from glyph.agent.loop import load_ctx_calib
    load_ctx_calib(await db.get_ctx_calib())

    # Set before the MCP block below: `_provisioned_mcp_configs` (via `_list_projects_for_mcp`)
    # reads `app.state.db` to enumerate projects, and Starlette's State raises AttributeError for
    # an unset key — so provisioning silently found zero projects on every real boot until this
    # moved above it (no request is served before `yield`, further down, so there is no window
    # where this is visible half-set).
    app.state.db = db

    # MCP client: connect configured servers (each connect is internally timeout-bounded; a failing
    # server is recorded as 'error' and never blocks startup). build_registry reads this module global.
    from glyph.mcp.config import McpServerConfig
    from glyph.mcp.manager import McpManager
    from glyph.mcp.secrets import SecretStore
    _mcp_configs = []
    for _c in LLM_SETTINGS.get("mcp_servers", []):
        try:
            _mcp_configs.append(McpServerConfig(**_c))
        except Exception:
            pass
    _mcp_configs.extend(await _godot_prov._provisioned_mcp_configs())
    from glyph.mcp.oauth import McpOAuthFlows
    mcp_oauth = McpOAuthFlows()
    mcp_manager = McpManager(
        _mcp_configs, secrets=SecretStore(db),
        oauth_flows=mcp_oauth,
        callback_uri=f"http://localhost:{config.SERVER_PORT}/api/mcp/oauth/callback",
    )
    try:
        await mcp_manager.connect_all()
    except Exception:
        pass
    app.state.mcp = mcp_manager

    engine = Engine(db, build_llm, build_registry, project_store, hub.broadcast,
                    max_steps=config.MAX_STEPS, context_limit=config.CONTEXT_TOKENS,
                    model_resolver=resolve_models, approvals=approvals,
                    approval_required=lambda: bool(LLM_SETTINGS.get("approve_risky")),
                    context_resolver=resolve_context_window, prompt_router=route_prompt_models,
                    context_learn=_learn_window, context_forget=_forget_learned_window,
                    context_recheck=recheck_context_window,
                    reflect_enabled=lambda: bool(LLM_SETTINGS.get("self_improve", True)),
                    embedder=_embedder,
                    verify_enabled=verifier_available,
                    step_limit=lambda: int(LLM_SETTINGS.get("max_steps", 0)),
                    auto_decompose_enabled=lambda: bool(LLM_SETTINGS.get("auto_decompose", True)),
                    llm_settings=LLM_SETTINGS,  # pass the LIVE settings dict (this module's instance)
                    ensure_provisioned=_godot_prov._ensure_provisioned)
    engine.process_manager = process_manager
    engine.on_run_end = lambda *a: _push_on_run_end(*a)     # late-bound, so a test can swap it
    # What each Improve button did, reachable in words and on the rhythm (`product_check`): the
    # same core functions the buttons call (phase 6, Task 4).
    engine.product_checks = _product_check_runner
    # Before the worker takes its first item: what a crash left of concurrent writing turns.
    await engine.recover_branches()
    engine.start()
    await engine.load_persisted_queue()
    # What the person said to a run this process never answered (it died with them in the mailbox):
    # each becomes a queued request — after the queue is loaded, so it joins a waiting run's item.
    await engine.recover_interjections()
    await engine.load_auto_approve()
    await engine.load_unattended()
    # The backstop under the per-gate answers: a prompt that reaches the approval manager anyway
    # (a call site added later, one missed) is answered rather than awaited for an unattended run.
    approvals.unattended = engine.is_unattended
    scheduler = Scheduler(db, engine,
                          archive_days=lambda: int(LLM_SETTINGS.get("skill_archive_days", 7)))
    scheduler.start()
    # The issue desk (github/desk.py) replaces the old watcher: it does nothing until a part is set
    # to Investigate, so there is no global switch to remember.
    from glyph.github.desk import IssueDesk
    from glyph.whole.run import whole_system
    issue_desk = IssueDesk(db, engine, LLM_SETTINGS, _repo_manager, home=config.GLYPH_HOME,
                           start_app=whole_system,
                           poll_seconds=float(LLM_SETTINGS.get("github_poll_seconds", 300)))
    issue_desk.start()
    app.state.issue_desk = issue_desk
    await db.reset_running_autopilots()   # no controller survives a restart → never silently resume
    # Backfill: make sure every connected github repo has its project (pointed at the clone) so it shows
    # in the project list + Improve/Atlas work — catches repos added before eager-project-creation existed.
    from glyph.github.dispatch import ensure_repo_project
    for _repo in await db.list_github_repos():
        try:
            await ensure_repo_project(db, _repo)
        except Exception:
            pass
    app.state.engine = engine
    engine.set_github_auth(_github_auth())
    app.state.process_manager = process_manager
    # No Steward daemon: with the Improve tab gone it would run autopilot shifts nobody can see or
    # stop. The issue-driven autopilot replaces it (docs/superpowers/specs/2026-11-28-issue-autopilot-direction.md).
    # Surface in-flight model calls (queued → running) to the UI, like the task queue.
    from glyph.agent.llm import set_llm_broadcast
    set_llm_broadcast(hub.broadcast)
    # A plugin package's own lifespan work (glyph/plugins/<name>/lifecycle.py), in declaration order
    # — the media watcher (images and video) starts here (glyph/media/lifecycle.py, via video's).
    for _life in plugin_packages.lifecycles():
        _life.startup(sys.modules[__name__])
    # Test-run process groups a previous Glyph could not stop (a crash, a kill, a double cancel):
    # recorded under GLYPH_HOME at spawn, reaped here — only when still running what was recorded.
    try:
        from glyph.whole.groups import reap_stale as _reap_whole_groups
        _reap_whole_groups()
    except Exception:                            # noqa: BLE001 - never the reason boot fails
        pass
    # Bring up the SearXNG search container, best-effort — never blocks boot, and is left
    # running on shutdown (warm reuse). Search depends on it, so Glyph starts it itself.
    async def _start_searxng():
        from glyph.searxng import ensure_searxng
        print(f"Glyph: SearXNG autostart → {await ensure_searxng()}")
    asyncio.create_task(_start_searxng())
    # The search browser container, beside it and under the same rules — but only when it is the
    # chosen search provider. Its first start BUILDS an image (minutes), so it runs in the
    # background; until it answers, search falls through to the other providers.
    async def _start_search_browser():
        from glyph.search import container
        try:
            status = await container.ensure_search_browser(
                provider=LLM_SETTINGS.get("search_provider") or "browser",
                url=LLM_SETTINGS.get("search_browser_url") or None)
        except Exception as exc:          # best-effort: never let it take anything else down
            status = f"error ({type(exc).__name__})"
        print(f"Glyph: search browser autostart → {status}")
    app.state.search_browser_task = asyncio.create_task(_start_search_browser())
    # The agent's own browser container (glyph/tools/browser_container.py), under the same rules:
    # started in the background, since its first start BUILDS an image; until it answers, the
    # agent's browser runs locally, headless, and says so. GLYPH_AGENT_BROWSER=local skips it.
    async def _start_agent_browser():
        from glyph.tools import browser_container
        try:
            status = await browser_container.ensure_agent_browser()
        except Exception as exc:          # best-effort: never let it take anything else down
            status = f"error ({type(exc).__name__})"
        print(f"Glyph: agent browser autostart → {status}")
    from glyph.tools import browser_container as _agent_browser
    app.state.agent_browser_task = (None if _agent_browser.mode() == "local"
                                    else asyncio.create_task(_start_agent_browser()))
    # The bot account can be renamed on GitHub without Glyph hearing of it (it was, 15/10), and the
    # co-author line on Glyph's commits is built from the login. Re-read it once per boot, in the
    # background; offline, the cached identity stands.
    if LLM_SETTINGS.get("github_bot_token"):
        asyncio.create_task(_refresh_bot_identity(keep_on_failure=True))
    # The phone door: the loopback listener `tailscale serve` points at. Only reopened here — the
    # serve mapping itself lives in tailscaled and survives a restart. A busy port must not stop boot.
    from glyph.phone.proxied import ServeListener
    app.state.phone_listener = ServeListener()
    # On app.state, not module level: a Lock binds to the first loop that contends it.
    app.state.phone_lock = asyncio.Lock()
    if (await db.get_setting("phone.enabled") == "1"
            and LLM_SETTINGS["auth_username"] and LLM_SETTINGS["auth_password_hash"]):
        try:
            await app.state.phone_listener.start(app, config.SERVE_PORT)
        except Exception as exc:                  # noqa: BLE001 - never the reason boot fails
            print(f"Glyph: the phone listener could not start on port {config.SERVE_PORT}: {exc}")
    try:
        await _list_chats_waiting_now(db)
    except Exception as exc:                      # noqa: BLE001 - never the reason boot fails
        print(f"Glyph: listing the chats waiting on you failed: {exc}")
    yield
    await app.state.phone_listener.stop()
    # A build still running at shutdown is abandoned (its docker CLI is killed); the next boot
    # resumes it from Docker's layer cache. The container itself is left running (warm reuse).
    _sb_task = getattr(app.state, "search_browser_task", None)
    if _sb_task is not None and not _sb_task.done():
        _sb_task.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await _sb_task
    _ab_task = getattr(app.state, "agent_browser_task", None)
    if _ab_task is not None and not _ab_task.done():
        _ab_task.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await _ab_task
    # Cancel any running autopilot loops BEFORE closing the engine/DB — an abandoned loop would keep
    # switching git branches and writing to a closing DB. Cancellation lets deliver_to_branch's restore
    # run, so the checkout is left on the user's branch.
    _ap_tasks = [t for t in _autopilot_tasks.values() if t is not None]
    for t in _ap_tasks:
        t.cancel()
    if _ap_tasks:
        await asyncio.gather(*_ap_tasks, return_exceptions=True)
    for _life in reversed(plugin_packages.lifecycles()):
        await _life.shutdown(sys.modules[__name__])
    await process_manager.stop_all(
        stop_containers=bool(LLM_SETTINGS.get("stop_containers_on_quit", False)),
    )
    await scheduler.stop()
    await engine.stop()
    if mcp_manager is not None:
        try:
            await mcp_manager.shutdown()
        except Exception:
            pass
    await db.close()


app = FastAPI(lifespan=lifespan)
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
)

_SESSION_TTL = 30 * 86400


@app.middleware("http")
async def _require_auth(request: Request, call_next):
    from glyph.auth import peer_is_loopback
    from glyph.phone.proxied import is_proxied
    p = request.url.path
    # A request carried by the `tailscale serve` listener needs a login even with network access off:
    # the middleware used to let everything through then, and that listener exists precisely when
    # the person IS reachable from elsewhere.
    if ((LLM_SETTINGS["network_access"] or is_proxied(request.scope)) and p.startswith("/api/")
            and p not in ("/api/login", "/api/logout", "/api/auth/status", "/api/auth/credentials", "/api/auth/network")
            and not peer_is_loopback(request)
            and not _valid_session(request.cookies.get("glyph_session"))):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return await call_next(request)


# ---- LLM provider settings -----------------------------------------------
# Mutable in-memory copy of the active connection, loaded from the DB at startup
# and updated on PUT /api/settings, so the engine picks up changes per task.
LLM_SETTINGS = {
    "base_url": config.OLLAMA_BASE_URL,
    "model": config.MODEL,            # default / primary model
    "api_key": "",
    # [{id, name, base_url, api_key, parallel}] — the model servers, primary first (see
    # glyph/model_servers.py). Empty = one primary built from base_url/api_key above, which stay the
    # primary's address and key for every older reader.
    "model_servers": [],
    "utility_model": "",  # smaller model for reflection/compression/titling ("" = use main)
    "execution_model": config.EXECUTION_MODEL,  # delegated sub-agents (execution) run on this ("" = use main)
    "worker_reasoning_effort": "",  # optional thinking depth override for workers ("" = inherit orchestrator)
    "role_reasoning_effort": {},    # per-role thinking depth overrides: {decomposition|verification|execution|utility|escalation: off|low|medium|high}
    "decomposition_model": "",  # model used to split big tasks into sub-tasks ("" = use main)
    "verification_model": "",   # model used to verify/judge task outcomes ("" = use main)
    "escalation_model": "",     # model used to retry a stuck leaf on a stronger model ("" = use main)
    "single_model": False,  # when True, every role runs the main model (build_llm override)
    "github_poll_seconds": 300,  # how often the issue desk polls GitHub
    "workspace": config.DEFAULT_WORKSPACE,  # where cloned repos live (<workspace>/repos/<slug>)
    "categories": [],     # [{"name": "kode", "model": "..."}] — chosen per session via /model
    "mcp_servers": [],    # [{"name","transport","command|url",...}] — external MCP servers
    # {server_name: trusted} — trust for a PROVISIONED server (e.g. a Fennara `fennara:...`
    # server), which is derived fresh every reload and so is never itself in `mcp_servers`. The
    # trust pill on a provisioned row has nowhere else to write; without this the toggle was a
    # silent no-op (C2).
    "mcp_trust_overrides": {},
    # {server_name: [tool, ...]} — the pin mirror of `mcp_trust_overrides` just above: a
    # provisioned server's `pinned` list is re-derived (to `DEFAULT_PINNED`) on every reload too,
    # so the panel's pin button has nowhere else to write either. Without this the pin control on
    # a provisioned row looked identical to the one beside it and did nothing.
    "mcp_pin_overrides": {},
    "approve_risky": False,  # "boss approves" mode: gate risky shell commands
    "browser_vision": False,  # attach page screenshots to the model (needs a vision model)
    "searxng_url": "http://localhost:8888",  # SearXNG instance for the search tool
    # Web search (glyph/search): which provider is asked first — the others are fallbacks. The
    # browser is a Chromium in a container Glyph starts (never a window on this machine); Brave is
    # an option with a key, never required.
    "search_provider": "browser",
    "search_browser_url": "http://localhost:8890",
    "brave_api_key": "",
    "model_routing": True,  # pick model by session category; off = always the main model
    "self_improve": True,   # reflect after each task to learn skills/memory (extra LLM call)
    # Chat composer default for the per-message Verify toggle. OFF: asking a question should not
    # need remembering to switch anything off. Dispatched runs are unaffected (verifier_available).
    "verify_before_done": False,
    "skill_archive_days": 7,  # auto-archive agent skills unused for N days (0 = off)
    "max_steps": 0,  # cap on tool-steps per task; 0 = no cap (run until done)
    "network_access": False,
    "auth_username": "",
    "auth_password_hash": "",
    "auto_decompose": True,   # auto-break-down large task leaves before execution (default on)
    "stop_containers_on_quit": False,  # stop Glyph's own browser Docker containers on shutdown
    "loop_nudge": config.LOOP_NUDGE,   # unproductive turns before nudge
    "loop_stop": config.LOOP_STOP,     # unproductive turns before abort
    "github_bot_token": "",   # bot PAT used for clone/push/PR against GitHub (never echoed back)
    "github_bot_login": "",   # cached `gh api user` login for the configured token
    "github_bot_id": "",      # ...and its numeric id: the noreply address on Glyph's commits needs it
    # {owner.lower(): app record} — the GitHub Apps Glyph works through (github/app_auth.py). Holds
    # each app's private key: a secret, never echoed back.
    "github_apps": {},
    # Appearance (redesign spec §1/§2). The theme id names a file in frontend/src/themes; an id the
    # frontend does not recognise falls back to the default there (getTheme/applyTheme), so the
    # backend stores it as a plain string rather than re-declaring the theme list. Motion is the
    # three levels frontend/src/motion/useMotion.ts resolves against the OS's reduced-motion
    # preference; the backend enforces the three because nothing downstream can fall back for it.
    "ui_theme": "tokyo-night",
    "ui_motion": "full",
}
# A plugin package's own settings (glyph/plugins/<name>/settings.py), after the host's. A key owned
# twice — by two packages, or by a package and the literal above — is an error, not a silent winner.
LLM_SETTINGS.update(plugin_packages.setting_defaults(LLM_SETTINGS))

# A client built by a path that never named a server waits on the primary's limiter, read live.
model_servers.set_settings_source(lambda: LLM_SETTINGS)

_SESSIONS: dict[str, int] = {}  # token → exp (unix timestamp)


def apply_loop_config() -> None:
    """Clamp loop-guard thresholds in LLM_SETTINGS and write them back to config.* module attrs.

    Called once at startup (after the DB settings load) and after each PUT /api/settings so that
    llm.py/loop.py pick up the new values without a restart — they read config.X at call time.
    """
    nudge = max(1, int(LLM_SETTINGS.get("loop_nudge", config.LOOP_NUDGE)))
    stop = max(nudge, int(LLM_SETTINGS.get("loop_stop", config.LOOP_STOP)))
    LLM_SETTINGS["loop_nudge"] = nudge
    LLM_SETTINGS["loop_stop"] = stop
    config.LOOP_NUDGE = nudge
    config.LOOP_STOP = stop


def _valid_session(token: str | None) -> bool:
    return bool(token) and token in _SESSIONS and _SESSIONS[token] > int(time.time())

approvals = ApprovalManager()

PROVIDER_PRESETS = [
    {"id": "ollama", "name": "Ollama", "base_url": "http://localhost:11434/v1"},
    {"id": "lmstudio", "name": "LM Studio", "base_url": "http://localhost:1234/v1"},
    {"id": "vllm", "name": "vLLM", "base_url": "http://localhost:8000/v1"},
    {"id": "llamacpp", "name": "llama.cpp", "base_url": "http://localhost:8080/v1"},
    {"id": "custom", "name": "Custom (OpenAI-compatible)", "base_url": ""},
]

# ---- factories (overridable in tests) ------------------------------------
def build_llm(model: str | None = None, explicit: bool = False, large: bool | None = None):
    """A client for `model` — a model id, or `"<server id>::<model id>"` — on its own server.

    Single-model mode collapses every role onto the main model, except a role explicitly placed on
    ANOTHER server (model_servers.effective_ref). `explicit=True` is a model the conversation chose
    for itself (agent/run_models.py): the collapse governs what follows Settings, not that choice.
    Synchronous, so it cannot ask the servers which of them holds an unqualified id: when the
    listing cache cannot tell, the client is built on the primary and settles its server before
    its first call. `large` is the model's tier when the caller knows it (a run knows its main
    model's); otherwise it is read from the model's window in the cached listing
    (agent/run_models.large_tier), unknown = small."""
    from glyph.agent import constrained
    from glyph.agent.constrained import provider_id_for
    from glyph import router_control

    ref = (model or str(LLM_SETTINGS.get("model") or "")) if explicit else \
        model_servers.effective_ref(model, LLM_SETTINGS)
    servers = model_servers.servers_from_settings(LLM_SETTINGS)
    server, resolved, certain = model_servers.resolve_now(ref, servers)
    if large is None:
        from glyph.agent.run_models import large_tier
        large = large_tier(model_servers.listed_window(
            f"{server.id}{model_servers.SEPARATOR}{resolved}", [server]))
    strict = constrained.should_use_strict(large, resolved)
    client = OllamaClient(
        model=resolved,
        base_url=server.base_url,
        api_key=server.api_key,
        strict_tool_grammar=strict,
        provider_id=provider_id_for(server.base_url, PROVIDER_PRESETS),
        server=server,
        node_hint=router_control.get_node_hint(server.id, resolved),
    )
    if not certain:
        async def _settle():
            s, _ = await model_servers.resolve(ref, servers)
            return s, provider_id_for(s.base_url, PROVIDER_PRESETS)
        client._late_server = _settle
    return client


async def _model_server(model: str) -> tuple[model_servers.ModelServer, str]:
    """The server a model reference runs on, and the plain id it is known by there."""
    return await model_servers.resolve(model or "", model_servers.servers_from_settings(LLM_SETTINGS))


_ctx_cache: dict[str, int] = {}
#: model -> a context window LEARNED from a provider rejecting a prompt. It outranks an advertised
#: ceiling (that is why it was learned) but describes one load, so it retires when the running
#: instance is observed to disagree, or when a call succeeds with a bigger prompt than it allows.
_ctx_learned: dict[str, int] = {}


async def load_context_windows(saved: dict, db) -> None:
    """Read the windows learned from rejections out of settings. A `ctx_window_` row (a pin from
    an older Glyph) is ignored: the model server reports its own window."""
    for k, v in saved.items():
        try:
            if k.startswith("ctx_learned_"):
                _ctx_learned[k[len("ctx_learned_"):]] = int(v or 0)
        except (TypeError, ValueError):
            pass


def _default_context_tokens(base_url: str | None = None) -> int:
    """Baseline window used when live detection fails; overridden by live detection or a cached value."""
    return config.CONTEXT_TOKENS


async def resolve_context_window(model: str) -> int:
    """The window to size compaction against, from the strongest evidence available.

    Order, strongest first: what a rejection taught us (unless the provider is seen running a
    different load), what the provider says is loaded, what the provider advertises, the last good value, the config default.

    `model` may name its server (`"mac::qwen"`): the probe asks THAT server, and every window is
    keyed by the plain model id, as it always was."""
    server, model = await _model_server(model)
    # Re-probe on every run (not cache-once): LM Studio JIT-reloads models with a DIFFERENT
    # window than configured, so a value cached at first use goes stale and the % reads wrong.
    # probe() is timeout-bounded and says whether it OBSERVED the running instance or only read
    # the architecture's ceiling; on failure we fall back to the last good value (or the config
    # default) so we never regress to a worse number.
    import logging

    from glyph.agent.context_detect import probe

    learned = int(_ctx_learned.get(model) or 0)
    n, observed = await probe(server.base_url, model, api_key=server.api_key)
    if n:
        _ctx_cache[model] = n   # remember the real window; ONLY cache successful probes
    if observed and n:
        # The running instance disagrees with a ceiling we learned from an earlier one. The ceiling
        # described a load that is gone, so retire it rather than let it outlive the model it was
        # about — that is how a 262144 Ollama load ended up served at 8192.
        if learned and learned != n:
            await _forget_learned_window(model)
        return n
    if learned:
        # Nothing observed. An ADVERTISED ceiling must not overrule a rejection we actually
        # received — advertising the weights' ceiling is precisely why the rejection happened.
        return learned
    if n:
        return n
    best = _ctx_cache.get(model, _default_context_tokens(server.base_url))
    logging.warning("Could not detect the model's context window for %r; using %d.", model, best)
    return best


async def _learn_window(model: str, window: int) -> None:
    """A provider named its real window while refusing a prompt. Remember it as provisional."""
    model = model_servers.plain(model)
    if not model or window <= 0:
        return
    _ctx_learned[model] = int(window)
    await app.state.db.set_setting(f"ctx_learned_{model}", str(int(window)))


async def recheck_context_window(model: str, prompt_tokens: int) -> int | None:
    """The model has just answered — ask the provider what it is actually loaded with.

    This exists because a cold provider cannot be asked. Ollama's /api/ps and LM Studio's
    `loaded_context_length` describe a RUNNING model; with nothing loaded, all that can be read is
    the model card, which states the architecture's ceiling — and a ceiling learned from an old
    rejection then outranks it for the whole run. The first answered call is the moment that
    question becomes answerable, so it is the moment to ask.

    Returns a corrected window, or None to leave the run's limit alone. Does nothing unless a
    learned ceiling is in force, so no probe is spent on the ordinary case."""
    ref, model = model, model_servers.plain(model)
    learned = int(_ctx_learned.get(model) or 0)
    if not learned:
        return None
    from glyph.agent.context_detect import probe
    try:
        server, _ = await _model_server(ref)
        n, observed = await probe(server.base_url, model, timeout=3.0, attempts=1,
                                  api_key=server.api_key)
    except Exception:
        n, observed = None, False
    if observed and n and n != learned:
        await _forget_learned_window(model)
        _ctx_cache[model] = n
        return n
    if prompt_tokens > learned:
        # The provider took a prompt bigger than the ceiling allows, so the ceiling is wrong even
        # though we could not observe what replaced it. Trust what went through, and let the next
        # run's probe settle the rest.
        await _forget_learned_window(model)
        return max(int(n or 0), prompt_tokens)
    return None


async def _forget_learned_window(model: str) -> None:
    """Evidence retired the ceiling: the running instance disagrees, or a bigger prompt went
    through. Clearing BOTH the live dict and the row matters — a value that survives in one of
    them comes back on the next restart and the silence starts over."""
    model = model_servers.plain(model)
    if not model:
        return
    _ctx_learned.pop(model, None)
    try:
        await app.state.db.set_setting(f"ctx_learned_{model}", "0")
    except Exception:
        pass


def resolve_models(session: dict) -> tuple:
    """session -> (main_model, utility_model) as Settings decide them (agent/run_models.py, the one
    place that reads the roles). A conversation's own model choice is applied by run_models."""
    from glyph.agent.run_models import settings_models
    return settings_models(session or {}, LLM_SETTINGS)


async def route_prompt_models(task: str, emit) -> str | None:
    """LLM prompt-router: when model_routing is on and categories exist, read the
    task and pick a category's model. Emits 'Evaluerer prompt…' + reasoning so the
    user always sees the step. Returns the chosen model name, or None (no routing)."""
    if LLM_SETTINGS.get("single_model"):
        return None                          # single-model mode: no routing, no classifier call
    if not LLM_SETTINGS.get("model_routing", True):
        return None
    cats = LLM_SETTINGS.get("categories", [])
    if not cats:
        return None
    from glyph.agent import events as ev
    from glyph.agent.router import route_prompt

    emit(ev.Notice(message="🔀 Evaluating prompt to pick the right model…"))
    router_llm = build_llm(LLM_SETTINGS.get("utility_model") or LLM_SETTINGS["model"])
    name = await route_prompt(task, cats, router_llm,
                              on_reasoning=lambda d: emit(ev.ReasoningToken(delta=d)))
    model = next((c["model"] for c in cats if c.get("name") == name and c.get("model")), None)
    if model:
        emit(ev.Notice(message=f"→ Selected category «{name}» · model: {model}"))
        return model
    return None


def _search_providers():
    """The web search layer as Settings configure it: the chosen provider first, then the others.
    Nothing here starts a browser — the browser provider is the search container's HTTP client."""
    from glyph.search import build_providers
    return build_providers(LLM_SETTINGS)


async def _tmux_optional_run_command(argv: list[str], cwd: str, timeout: float = 120) -> str:
    """`_run_command`, except that asking tmux about sessions on a machine without tmux answers
    "none" instead of raising. A macOS editor is opened with `open -a` and never lives in tmux, but
    the dev-env machinery still asks tmux what is running first — so a fresh install with no tmux
    could never open the editor Fennara needs, and the model was told to restart one instead."""
    if argv and argv[0] == "tmux" and shutil.which("tmux") is None:
        return ""
    return await _run_command(argv, cwd, timeout)


def _preview_project(project_id: str | None):
    """(parts, project_id) for the `preview` tool, resolved per call — a session's project directory
    can be set after the registry was built."""
    async def resolve():
        return (await _devenv_parts(project_id) if project_id else []), (project_id or "")
    return resolve


async def _preview_status(project_id: str, parts):
    """Is the app already up, and on what address? Never starts anything.

    `environment_status` reports state and says nothing about addresses — the URL is observed off a
    service's own output at START time and adopted into `projects.preview_url` (devenv/observe.py).
    So for an environment that is already running, the project row is where the observed address
    lives, and it is carried here in the shape `start_environment` returns so both paths read alike.
    """
    from glyph.devenv.plan import resolve_project_plan
    if not parts or (shutil.which("tmux") is None
                     and not all(s.where == "app" for s in resolve_project_plan(parts))):
        return {}
    from glyph.devenv.runner import environment_status
    status = await environment_status(app.state.db, project_id, parts,
                                      run_command=_tmux_optional_run_command)
    if not status.get("running"):
        return status            # nothing is up: the caller starts it, which is what observes a URL
    proj = await app.state.db.get_project(project_id) or {}
    url = (proj.get("preview_url") or "").strip()
    if not url:
        # The start read the pane once, at ready — a banner that printed a moment later was never
        # seen or adopted. Read the live panes now; an address found is adopted, so it sticks.
        from glyph.devenv.runner import observe_running_url
        from glyph.improve.smoke import address_answers, http_boot_smoke
        seen = await observe_running_url(app.state.db, project_id, parts,
                                         run_command=_tmux_optional_run_command,
                                         smoke=http_boot_smoke, answers=address_answers)
        url = seen.get("url") or ""
    return {**status, "preview": {"url": url}, "host_services": _host_services(parts)}


def _host_services(parts) -> int:
    """How many services run on this machine and could print an address at all. A compose-only or
    editor-only project has none, and waiting for its banner would only waste the look."""
    try:
        from glyph.devenv.plan import resolve_project_plan
        return sum(1 for s in resolve_project_plan(parts) if s.where == "host")
    except Exception:
        return 1


async def _preview_start(project_id: str, parts):
    """Start it, the same way the Start button does — including the provisioning the button does."""
    from glyph.devenv.plan import resolve_project_plan
    if not parts:
        return {"ok": False, "error": "no project directory"}
    if shutil.which("tmux") is None and not all(s.where == "app" for s in resolve_project_plan(parts)):
        return {"ok": False, "error": "tmux is not installed — `brew install tmux` and try again"}
    await _godot_prov._ensure_provisioned(project_id)
    from glyph.devenv.runner import start_environment
    from glyph.improve.smoke import http_boot_smoke
    started = await start_environment(app.state.db, project_id, parts,
                                      run_command=_tmux_optional_run_command, smoke=http_boot_smoke,
                                      fennara_status=_godot_editor._fennara_status_for(project_id))
    return {**started, "host_services": _host_services(parts)}


def build_registry(store=None, disabled=None, *, project_id=None):
    disabled = disabled or set()
    from glyph.builtin import builtin_tools
    tools = [
        ShellTool(),
        BrowserTool(vision=bool(LLM_SETTINGS.get("browser_vision"))),
        SearchTool(providers=_search_providers()),
        RememberTool(store),  # save user-given rules into this project's memory
        LearnTool(store),  # save procedures the agent discovers as reusable skills
        ChecklistTool(),
        GithubTool(),
        # What shipped since the website last changed — on request (find_tool); the engine wires the
        # project, its Glyph dir and the run's clarify asker.
        ReleaseGapTool(),
        # What is known about the business, each claim with its source — on request (find_tool);
        # the engine wires the project, its Glyph dir, a reading client and the search providers.
        BusinessPictureTool(),
        # What an Improve button did — scan, audit, UX walk, design review, user test — asked for in
        # words or run on the `survey` rhythm, through the same code (phase 6). On request.
        ProductCheckTool(),
    ]
    # The eye. `glyph.devenv` could start the app and read the address it printed, but was imported
    # only here — so it ran only when a person pressed Start, and a run could not look at anything.
    # Measured: 67 verification runs, 48 screenshots, all of them in Godot where looking is one
    # call; zero browser opens, where it was six steps and no URL.
    #
    # It is turned off by its OWN name, not by the general browser's. The two are different
    # capabilities: `browser` is the open web, `preview` is this project's own app and nothing else.
    # A review or explore run has the web browser denied and keeps this deliberately — a reviewer
    # that cannot look at the screen certifies whatever the tests happened to assert, which is the
    # failure this exists to end. PLAN MODE denies it by name (engine.PLAN_MODE_BLOCKED), because
    # starting the app is an action and a planning run may not act.
    tools.append(PreviewTool(project=_preview_project(project_id),
                             status=_preview_status, start=_preview_start))
    # The whole system for a TEST — every repository together, reaped after; on request, and only
    # for 2+ repositories (the `whole_system` plugin). The engine wires its Glyph dir and asker.
    from glyph.tools.whole_system import WholeSystemTool
    tools.append(WholeSystemTool(project=_preview_project(project_id), line=_work_branch))
    # Images (plugins/images): only when switched on, and not once every model server is known to
    # serve no image model — unknown is not "none", as for video below.
    if LLM_SETTINGS.get("image_gen_enabled"):
        from glyph.media import discovery as _image_discovery
        from glyph.plugins.images.tool import ImageTool
        _image_servers = lambda: model_servers.servers_from_settings(LLM_SETTINGS)  # noqa: E731
        if _image_discovery.offers("image", _image_servers()) is not False:
            tools.append(ImageTool(settings=lambda: LLM_SETTINGS, servers=_image_servers))
    # Video (plugins/video): only when switched on, and not once every model server is known to serve
    # no video model. Unknown is not "none": the first run after boot must not lose the tool to a
    # discovery cache nothing has filled yet — the tool itself says so if no server offers video.
    if LLM_SETTINGS.get("video_gen_enabled"):
        from glyph.media import discovery as _video_discovery
        from glyph.plugins.video.tool import VideoTool
        _video_servers = lambda: model_servers.servers_from_settings(LLM_SETTINGS)  # noqa: E731
        if _video_discovery.offers("video", _video_servers()) is not False:
            tools.append(VideoTool(settings=lambda: LLM_SETTINGS, servers=_video_servers))
    # Computer use: only when Cua Driver is installed and the controller exists. The engine binds it
    # for a normal, attended session's own run; sub-agents and other run kinds never keep it.
    from glyph.plugins.computer import driver as _computer_driver
    if computer_controller is not None and _computer_driver.installed():
        from glyph.plugins.computer.tool import ComputerTool
        tools.append(ComputerTool(computer_controller))
    for _meta, factory in builtin_tools():
        tools.append(factory())
    # The shell's and python's GUI gate (glyph/tools/gui_commands.py): while Cua Driver is
    # installed, a command that drives apps on the screen is refused in favour of the `computer`
    # tool; read at call time, through the module, so an install mid-session counts.
    for _t in tools:
        if _t.name in ("shell", "python") and hasattr(_t, "computer_installed"):
            _t.computer_installed = lambda: _computer_driver.installed()
    _godot = next((t for t in tools if t.name == "godot"), None)
    if _godot is not None:
        _godot.editor_opener = _godot_editor._editor_opener(project_id)
    # A write to a file the Godot editor tracks goes THROUGH the editor (Fennara), made by the files
    # tool itself instead of refused — used only when the engine marks the run Fennara-backed.
    _files = next((t for t in tools if t.name == "files"), None)
    if _files is not None and hasattr(_files, "fennara_write") and project_id:
        _files.fennara_write = _godot_editor.fennara_writer_for(project_id)
    if LLM_SETTINGS.get("godot_backend") == "fennara" and _godot is not None:
        # open_editor is not a CLI run: it opens the editor through the dev environment, which is
        # exactly what Fennara needs and what a model otherwise attempts through the shell.
        _godot.allowed_actions = {"export", "open_editor"}
    # MCP: the gateway (mcp_search/mcp_call) + a native adapter per pinned tool, when any server is
    # connected. Trust gating (the approver) is wired per-run in the engine (Phase 3).
    from glyph.mcp.adapter import build_mcp_tools
    tools.extend(build_mcp_tools(mcp_manager, project_id=project_id,
                                 editor_starter=_godot_editor._editor_starter(project_id),
                                 editor_restarter=_godot_editor._editor_restarter(project_id)))
    tools = [t for t in tools if t.name not in disabled]

    # Every tool the run MAY use is built here; which of them the model is SHOWN is the engine's
    # decision (a small core per run type, plus what the run's evidence says — engine.expose_core),
    # because only the engine knows whether this is a top-level run, a sub-agent or a verifier.
    reg = ToolRegistry(tools)
    img = reg.get("image")
    if img is not None:
        img.files = reg.get("files")   # the SAME FilesTool this run's paths are wired into (spec §6.1)
    vid = reg.get("video")
    if vid is not None:
        vid.files = reg.get("files")   # confined exactly as the image tool is
    return reg


def project_dir(project_id: str) -> str:
    return os.path.join(config.GLYPH_HOME, "projects", project_id)


def project_store(project_id: str, employee_id: str | None = None) -> KnowledgeStore:
    pdir = project_dir(project_id)
    emp = os.path.join(pdir, "employees", employee_id) if employee_id else None
    return KnowledgeStore(config.GLOBAL_DIR, pdir, emp)


# ---- broadcast hub --------------------------------------------------------
class Hub:
    def __init__(self):
        self.queues: set[asyncio.Queue] = set()

    def register(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self.queues.add(q)
        return q

    def unregister(self, q: asyncio.Queue) -> None:
        self.queues.discard(q)

    def broadcast(self, data: dict) -> None:
        # Stamped once, here, where every sender passes — the engine, the process manager, the
        # model client — so a join can tell what a screen already has from what it missed.
        _live_view.stamp(data)
        for q in self.queues:
            q.put_nowait(data)


hub = Hub()


@app.get("/health")
async def health():
    import socket
    # `name` gives the desktop connection screen + badge a recognisable server label.
    # `model` is the one actually in use, not `config.MODEL` — that is only the boot default, and
    # reporting it after the user has chosen another says a model is running that isn't. (It read
    # `qwen2.5-coder:14b` on a box configured for `qwen3.8:27b-mlx`, and cost real diagnosis time.)
    return {"status": "ok", "model": LLM_SETTINGS.get("model") or config.MODEL,
            "name": socket.gethostname()}


@app.get("/api/search")
async def search(q: str = ""):
    return await app.state.db.search_messages(q)


@app.get("/api/queue")
async def queue():
    return await app.state.engine.queue_snapshot()


@app.get("/api/llm-queue")
async def llm_queue():
    """In-flight model calls (queued → running) so the UI can show them, like the task queue — and
    each server's measured writing speed (agent/llm.py `llm_speed`), as the `llm_queue` push has."""
    from glyph.agent.llm import llm_queue_snapshot, llm_speed
    return {"calls": llm_queue_snapshot(), "speed": llm_speed()}


@app.post("/api/queue/pause")
async def queue_pause():
    await app.state.engine.pause()
    return {"ok": True, "paused": True}


@app.post("/api/queue/resume")
async def queue_resume():
    await app.state.engine.resume()
    return {"ok": True, "paused": False}


@app.post("/api/sessions/{session_id}/pause-after-task")
async def arm_pause_after_task(session_id: str):
    """Ask a running plan to stop when its CURRENT task finishes.

    Deliberately not the queue's pause. That one gates the worker between queue items, which is no
    help once a plan run has started — one `_run` walks the whole tree — and pausing the queue would
    also stop anything else you wanted to start meanwhile. This stops one session at a task boundary
    and leaves the worker free. Resume by running the plan again: the tree is on disk, so the same
    `next_leaf` walk continues where it stopped."""
    await app.state.engine.arm_pause_after_task(session_id)
    return {"ok": True, "armed": True}


@app.delete("/api/sessions/{session_id}/pause-after-task")
async def cancel_pause_after_task(session_id: str):
    await app.state.engine.disarm_pause_after_task(session_id)
    return {"ok": True, "armed": False}


class QueueMove(BaseModel):
    session_id: str
    direction: str  # "up" | "down"


@app.post("/api/queue/move")
async def queue_move(body: QueueMove):
    ok = await app.state.engine.move(body.session_id, body.direction)
    return {"ok": ok}


class QueueRemove(BaseModel):
    session_id: str
    # A row's `item_id` from the queue snapshot: that one item. Omitted, every queued item of the
    # session goes — a session can be queued more than once.
    item_id: int | None = None


@app.post("/api/queue/remove")
async def queue_remove(body: QueueRemove):
    ok = await app.state.engine.remove(body.session_id, item_id=body.item_id)
    return {"ok": ok}


# ---- filesystem (folder picker) -------------------------------------------
class FsMkdir(BaseModel):
    parent: str = ""
    name: str


def _nearest_existing_dir(path: str, home: str) -> str:
    cur = path
    while cur:
        if os.path.isdir(cur):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return home


@app.get("/api/fs/dirs")
async def list_fs_dirs(path: str = "", show_hidden: bool = False, fallback: bool = False):
    """List subdirectories on the server for the in-app folder picker (browser & remote clients)."""
    home = os.path.abspath(os.path.expanduser("~"))
    raw = path.strip()
    target = os.path.abspath(os.path.expanduser(raw)) if raw else home
    if not os.path.isdir(target):
        if fallback:
            target = _nearest_existing_dir(target, home)
        elif os.path.exists(target):
            return JSONResponse({"error": "Not a folder"}, status_code=400)
        else:
            return JSONResponse({"error": "Folder not found"}, status_code=404)
    dirs: list[dict[str, str]] = []
    try:
        with os.scandir(target) as it:
            for entry in it:
                if not show_hidden and entry.name.startswith("."):
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=True)
                except OSError:
                    continue
                if is_dir:
                    dirs.append({"name": entry.name, "path": os.path.join(target, entry.name)})
    except PermissionError:
        return JSONResponse({"error": "Permission denied"}, status_code=403)
    except OSError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    dirs.sort(key=lambda d: d["name"].lower())
    parent_dir = os.path.dirname(target)
    return {
        "path": target,
        "parent": None if parent_dir == target else parent_dir,
        "home": home,
        "dirs": dirs,
    }


@app.post("/api/fs/mkdir")
async def create_fs_dir(body: FsMkdir):
    """Create a single new subfolder inside an existing directory on the server."""
    clean_name = body.name.strip()
    if (not clean_name or clean_name in (".", "..")
            or "/" in clean_name or "\\" in clean_name or "\x00" in clean_name):
        return JSONResponse({"error": "Invalid folder name"}, status_code=400)
    home = os.path.abspath(os.path.expanduser("~"))
    parent = os.path.abspath(os.path.expanduser(body.parent.strip())) if body.parent.strip() else home
    if not os.path.isdir(parent):
        return JSONResponse({"error": "Parent folder not found"}, status_code=404)
    target = os.path.join(parent, clean_name)
    if os.path.exists(target):
        return JSONResponse({"error": f"'{clean_name}' already exists"}, status_code=409)
    try:
        os.mkdir(target)
    except PermissionError:
        return JSONResponse({"error": "Permission denied"}, status_code=403)
    except OSError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    return {"ok": True, "path": target, "name": clean_name}


# ---- projects -------------------------------------------------------------
class ProjectCreate(BaseModel):
    name: str
    role: str = ""
    root_dir: str | None = None


class ProjectPatch(BaseModel):
    role: str | None = None
    root_dir: str | None = None
    preview_url: str | None = None
    goal: str | None = None
    reasoning_effort: str | None = None
    desk_worker_model: str | None = None
    desk_tester_model: str | None = None
    desk_start_containers: bool | None = None


@app.get("/api/projects")
async def list_projects():
    return await app.state.db.list_projects()


@app.post("/api/projects")
async def create_project(body: ProjectCreate):
    pid = uuid.uuid4().hex
    root = _normalize_working_dir(body.root_dir) or ""
    await app.state.db.create_project(pid, body.name, body.role, root)
    return {"id": pid, "name": body.name, "role": body.role, "root_dir": root}


@app.patch("/api/projects/{project_id}")
async def patch_project(project_id: str, body: ProjectPatch):
    if body.role is not None:
        await app.state.db.set_project_role(project_id, body.role)
    if body.root_dir is not None:
        await app.state.db.set_project_root_dir(project_id, _normalize_working_dir(body.root_dir) or "")
    if body.preview_url is not None:
        await app.state.db.set_project_preview_url(project_id, body.preview_url.strip())
    if body.goal is not None:
        await app.state.db.set_project_goal(project_id, body.goal.strip())
    if body.reasoning_effort is not None:
        from glyph.agent.effort import normalize_effort
        await app.state.db.set_project_reasoning_effort(
            project_id, normalize_effort(body.reasoning_effort))
    if body.desk_worker_model is not None:
        await app.state.db.set_project_desk_worker(project_id, body.desk_worker_model.strip())
    if body.desk_tester_model is not None:
        await app.state.db.set_project_desk_tester(project_id, body.desk_tester_model.strip())
    if body.desk_start_containers is not None:
        await app.state.db.set_project_desk_containers(project_id, body.desk_start_containers)
    return {"ok": True}


class ProjectMemorySwitch(BaseModel):
    enabled: bool


@app.put("/api/projects/{project_id}/memory")
async def set_project_memory(project_id: str, body: ProjectMemorySwitch):
    """Switch this project's memory on or off. Off: Glyph neither uses nor saves its facts; they are
    kept, and the person can still edit them in the Memory panel."""
    store = project_store(project_id)
    store.set_project_memory(body.enabled)
    return {"ok": True, "memory_enabled": store.project_memory_enabled}


class SurfacesBody(BaseModel):
    surfaces: list[dict] = []
    accounts: list[dict] = []


@app.get("/api/projects/{project_id}/surfaces")
async def get_surfaces(project_id: str):
    """The project's surfaces and accounts, without any password."""
    from glyph.knowledge.surfaces import parse, public
    proj = await app.state.db.get_project(project_id) or {}
    surfaces, accounts = parse(proj.get("surfaces") or "")
    return {"ok": True, **public(surfaces, accounts)}


# ---- the business picture ---------------------------------------------------------------------------
# Derived from the project's repositories, the person's answers and the web; recomputed lazily when
# it is read and its sources changed (glyph.business.picture). Read-only: there is no edit route.

#: One background reading per project at a time; a second read while one runs joins it.
_picture_jobs: dict[str, asyncio.Task] = {}
#: The wall-clock bound on one background reading (a reading pass is at most 600s of it).
PICTURE_TIMEOUT_S = 900.0


def _picture_means():
    """(a reading client with thinking off, the search providers) for a picture read outside a run —
    the utility model when one is set, as the other background model calls here do."""
    from glyph.agent.engine import _set_effort
    llm = build_llm(LLM_SETTINGS.get("utility_model") or LLM_SETTINGS.get("model"))
    _set_effort(llm, "off")
    return llm, _search_providers()


async def _picture_job(project_id: str, parts: list[dict], pdir: str, name: str, llm, providers) -> None:
    from glyph.business.picture import ensure_bounded
    try:
        await ensure_bounded(project_id, parts, pdir, timeout=PICTURE_TIMEOUT_S,
                             llm_for_extraction=llm, providers=providers, project_name=name)
    finally:
        hub.broadcast({"type": "picture", "project_id": project_id})


@app.get("/api/projects/{project_id}/picture")
async def get_picture(project_id: str):
    """The stored picture, plus `stale` (its sources changed since it was read) and `updating` (a
    reading is under way). When stale, one background reading starts — a second request while it
    runs joins it. An error never reaches the client: it lands on the picture as a failed leg."""
    from glyph.business.picture import is_stale, picture_parts
    from glyph.knowledge.business_picture import Picture, PictureStore
    db = app.state.db
    proj = await db.get_project(project_id)
    if proj is None:
        return JSONResponse({"ok": False, "error": "no such project"}, status_code=404)
    pdir = project_dir(project_id)
    parts = await picture_parts(db, project_id)
    job = _picture_jobs.get(project_id)
    running = job is not None and not job.done()
    stale = False
    if parts and not running:
        llm, providers = _picture_means()
        try:
            stale = await is_stale(project_id, parts, pdir, llm_for_extraction=llm, providers=providers)
        except Exception:                                   # noqa: BLE001 — read it anyway; the job says why
            stale = True
        if stale:
            task = asyncio.create_task(_picture_job(project_id, parts, pdir, proj.get("name") or "",
                                                    llm, providers))
            _picture_jobs[project_id] = task
            task.add_done_callback(lambda t, pid=project_id: _picture_jobs.pop(pid, None)
                                   if _picture_jobs.get(pid) is t else None)
            running = True
    from glyph.knowledge.project_facts import ProjectFacts
    pic = PictureStore(pdir).load() or Picture(project_id=project_id)
    # Questions are read live: one answered a moment ago must not be offered again.
    pic.open_questions = ProjectFacts(pdir).open_questions()
    return {"ok": True, **pic.to_dict(), "stale": stale or running, "updating": running,
            "has_repository": bool(parts)}


class PictureAnswer(BaseModel):
    key: str
    value: str
    #: Where the person gave it — said back to them later ("you said on … on the command line").
    where: str = "in the project overview"


#: The places an answer can be given outside the conversation.
ANSWER_PLACES = ("in the project overview", "on the command line")


@app.post("/api/projects/{project_id}/picture/answers")
async def answer_picture_question(project_id: str, body: PictureAnswer):
    """The person answers a question Glyph asked (the Overview's one control). Remembered with its
    date and "in the project overview"; the open question closes."""
    from glyph.knowledge.project_facts import BUSINESS_KEYS, ProjectFacts
    key, value = body.key.strip(), body.value.strip()
    if key not in BUSINESS_KEYS:
        return JSONResponse({"ok": False, "error": f"{key!r} is not a business question"}, status_code=400)
    if body.where not in ANSWER_PLACES:
        return JSONResponse({"ok": False, "error": f"where must be one of: {', '.join(ANSWER_PLACES)}"},
                            status_code=400)
    if not value:
        return JSONResponse({"ok": False, "error": "an empty answer is not an answer"}, status_code=400)
    facts = ProjectFacts(project_dir(project_id))
    if key == "website_part":
        from glyph.business.picture import picture_parts
        from glyph.tools import release_gap as rg
        names = [p["name"] for p in await picture_parts(app.state.db, project_id)]
        match = rg._match(value, names)
        if match is None:
            return JSONResponse({"ok": False, "error": f"{value!r} is not one of this project's "
                                                       "repositories", "parts": names}, status_code=400)
        value = match
        facts.set(rg.PARTS_KEY, json.dumps(sorted(names)), source="asked")
    fact = facts.answer(key, value, where=body.where)
    hub.broadcast({"type": "picture", "project_id": project_id})
    return {"ok": True, "key": key, "value": fact.value, "source": facts.describe(fact)}


@app.delete("/api/projects/{project_id}/picture/answers/{key}")
async def forget_picture_answer(project_id: str, key: str):
    """Forget a remembered answer (the row's Forget action). It is asked again when it decides
    something."""
    from glyph.knowledge.project_facts import BUSINESS_KEYS, ProjectFacts
    if key not in BUSINESS_KEYS:
        return JSONResponse({"ok": False, "error": f"{key!r} is not a business question"}, status_code=400)
    facts = ProjectFacts(project_dir(project_id))
    facts.forget(key)
    if key == "website_part":
        from glyph.tools import release_gap as rg
        facts.forget(rg.PARTS_KEY)
    hub.broadcast({"type": "picture", "project_id": project_id})
    return {"ok": True}


@app.put("/api/projects/{project_id}/surfaces")
async def put_surfaces(project_id: str, body: SurfacesBody):
    """Replace the configuration.

    An account's `password` field is deliberately asymmetric between absent and empty:

    - ABSENT (the key is not in the dict) means KEEP the stored password. The UI never receives
      the value, so it cannot send it back — reading the omission as "clear it" would erase the
      credential on every edit that doesn't touch it.
    - An explicit empty string ("") means CLEAR it. That is the only way to deliberately remove a
      password. A caller (e.g. an edit form) must therefore OMIT the key when the user hasn't typed
      a new password — a form that always submits a blank `password` field would wipe every stored
      credential on every save.

    "Keep" means keep THIS RECORD's password — and a record's identity cannot be recovered from a
    name, because a name is exactly the thing a rename changes and exactly the thing any caller can
    assert about itself. Two earlier attempts tried to key this off the submitted name (plus, in a
    second pass, a same-request name-collision check) — both let a row that was never the record it
    claimed to be inherit that record's password. Identity here instead comes from `ref`: the index
    `surfaces.public()` issued the account at, in ITS OWN response. A caller can only echo a `ref`
    it was actually handed — it cannot manufacture one that names a record it never read, except by
    guessing an in-range index, which gets it exactly what reading that index would have (see
    `surfaces.public`'s docstring: this is an integrity guarantee, not an authorization boundary). A
    row with no `ref` — new, or from a caller that never tracked one — inherits nothing, even if its
    name happens to match something stored; an out-of-range or non-integer `ref` also inherits
    nothing, rather than raising. Each `ref` is consumed AT MOST ONCE per request: a stored record is
    one record, so if two rows cite the same one, only the first inherits it — otherwise a caller
    holding stale refs (or one deliberately duplicating a row) could fan one password out across
    several accounts."""
    from glyph.knowledge.surfaces import Account, Surface, dump, parse
    proj = await app.state.db.get_project(project_id) or {}
    _, existing = parse(proj.get("surfaces") or "")
    surfaces = [Surface(name=str(s.get("name") or "").strip(), url=str(s.get("url") or "").strip(),
                        part=str(s.get("part") or "").strip(),
                        account=str(s.get("account") or "").strip())
                for s in body.surfaces if isinstance(s, dict)]
    accounts = []
    claimed: set[int] = set()      # a stored record is ONE record: at most one row may inherit it
    for a in body.accounts:
        if not isinstance(a, dict):
            continue
        password = a.get("password")
        ref = a.get("ref")
        usable = isinstance(ref, int) and not isinstance(ref, bool) and 0 <= ref < len(existing) \
            and ref not in claimed
        inherited = existing[ref].password if usable else ""
        if usable:
            claimed.add(ref)
        accounts.append(Account(
            name=str(a.get("name") or "").strip(), username=str(a.get("username") or ""),
            password=str(password) if password is not None else inherited,
            sign_in_url=str(a.get("sign_in_url") or "").strip()))
    await app.state.db.set_project_surfaces(project_id, dump(surfaces, accounts))
    return {"ok": True}


def _refuse_hidden_project(project_id: str) -> JSONResponse | None:
    """The No-project project holds every No-project chat; deleting or resetting it would take
    them all, and boot would only re-create an empty one."""
    if project_id == config.NO_PROJECT_ID:
        return JSONResponse({"ok": False, "error": "the No-project space cannot be deleted or reset"},
                            status_code=400)
    return None


@app.delete("/api/projects/{project_id}")
async def delete_project(project_id: str):
    if (refused := _refuse_hidden_project(project_id)) is not None:
        return refused
    proj = await app.state.db.get_project(project_id)
    if proj is None:
        return JSONResponse({"ok": False, "error": "no such project"}, status_code=404)

    # Project ids are generated as single path components. Do not let an id from the URL turn
    # `os.path.join` into an absolute path or a `..` path outside Glyph's projects directory.
    if (not project_id or project_id in (".", "..") or os.path.isabs(project_id)
            or "/" in project_id or "\\" in project_id):
        return JSONResponse({"ok": False, "error": "unsafe project data directory"}, status_code=400)
    pdir = os.path.abspath(project_dir(project_id))

    # A live autopilot shift would outlive the delete and re-create what we are about to remove —
    # its next run calls `ensure_provisioned`, which would re-open the Fennara subprocess for a
    # project that no longer exists. `reset_project` already refuses rather than guess when a start
    # is still in flight (its slot is reserved SYNCHRONOUSLY with None); the same rule holds here.
    if project_id in _autopilot_tasks:
        task = _autopilot_tasks[project_id]
        if task is None:
            # 409 rather than a 200 carrying ok:false. `apiFetch` does not throw on a non-2xx, so
            # the STATUS alone was not enough either — `api.deleteProject` now reports it and the
            # store only forgets the project on success. A refusal shaped like a success made the
            # project vanish from the UI while still existing, and reappear on the next reload.
            return JSONResponse(status_code=409, content={
                "ok": False,
                "error": "an autopilot shift is starting for this project — try again shortly"})
        _autopilot_tasks.pop(project_id, None)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass          # the shift's cancellation, not this request's — see below
        except Exception:
            pass

    # A project's root/part/session directory is the user's checkout, not Glyph's knowledge store.
    # Check after cancelling autopilot so a live writer cannot change the roots during this audit.
    # Refuse the delete rather than recursively removing a checkout if one was accidentally pointed
    # at (or nested inside) Glyph's project directory.
    sessions = await app.state.db.list_sessions(project_id)
    parts = await app.state.db.list_parts(project_id)
    source_roots = [proj.get("root_dir"), *(p.get("root_dir") for p in parts),
                    *(s.get("working_dir") for s in sessions)]
    real_pdir = os.path.realpath(pdir)
    for root in source_roots:
        if not root:
            continue
        real_root = os.path.realpath(root)
        try:
            overlaps = os.path.commonpath([real_pdir, real_root]) == real_pdir
        except ValueError:
            overlaps = False
        if overlaps:
            return JSONResponse({"ok": False, "error": "project data directory contains a source checkout"},
                                status_code=409)

    # Read the session ids while the rows still exist: after the delete there is no way left to
    # find which sessions' sudo/ssh passwords this project was holding in RAM.
    for session in sessions:
        app.state.engine.forget_sudo(session["id"])
    await app.state.db.delete_project(project_id)
    # After the rows are gone, so nothing can re-derive the config between the two steps.
    await _godot_prov._release_provisioned(project_id)
    shutil.rmtree(pdir, ignore_errors=True)  # on-disk knowledge/docs
    return {"ok": True}


# How long a reset waits, after asking a running session to stop, for it to actually leave
# `Engine._running` before giving up and refusing to delete anything. `request_stop` only flips a
# cooperative flag checked at the run's own loop boundaries (a streamed LLM chunk, a finished tool
# call) — the project's worker (`Engine._work`) clears `_running` when the run is over, and there is no
# per-project event to await, only something to poll for. Long enough for an ordinary loop boundary to land; short
# enough that an HTTP request from the project-settings dialog doesn't hang on a run stuck outside
# any `should_stop` check.
_RESET_SESSION_STOP_TIMEOUT = 5.0
_RESET_SESSION_POLL_INTERVAL = 0.1


async def _await_session_stopped(eng, project_id: str) -> str | None:
    """Poll `Engine.project_running_session_id` until this project has nothing actually EXECUTING, or
    the timeout above elapses. Returns the session id still running when it gives up, or None if it
    genuinely stopped in time.

    Deliberately scoped to the running item only, not `project_session_ids`'s full running+queued
    list: a merely PENDING session does nothing until the worker reaches it in turn — nothing dequeues
    it on its own — so waiting for the whole list to empty out would time out even when nothing of the
    project is actually running, refusing resets that have nothing live to wait for at all."""
    deadline = time.monotonic() + _RESET_SESSION_STOP_TIMEOUT
    sid = eng.project_running_session_id(project_id)
    while sid is not None and time.monotonic() < deadline:
        await asyncio.sleep(_RESET_SESSION_POLL_INTERVAL)
        sid = eng.project_running_session_id(project_id)
    return sid


@app.post("/api/projects/{project_id}/reset")
async def reset_project(project_id: str):
    """Forget everything Glyph learned about this project, so a scan can start from scratch.

    KEPT: the project itself, its GitHub repo link, its variables, and its parts — a part is a
    checkout path the user typed, and without at least two of them the integration scan refuses to
    run (`run_integration_scan`: "a scan needs at least two parts with existing directories"). Kept
    too, by decision rather than by omission: the three slug-scoped GitHub watermarks, so the watcher
    does not re-triage every issue it has already handled — `Database.clear_project_learning`'s
    docstring holds the reasoning, and `ResetProjectCard.tsx` tells the user.

    NEVER TOUCHED: the user's own repositories. `docs/atlas/`, `docs/components/manifest.json`,
    `<repo>/.glyph/`, and every `glyph/atlas`, `improve/autopilot`, `improve/fix-*` and
    `initiative/*` branch are left exactly as they are. A task tree stored in Glyph's own project
    directory goes with the rest of this reset: `resolve_blueprint_base` (`knowledge/blueprint.py`)
    resolves an existing slug by wherever its `blueprints/<slug>/` tree ALREADY lives, not by where
    the session's working directory points now, so whether a given session's tree is here depends on
    where it was first written, not on where the session points today. Every session's scope answers
    (`blueprint.py`) go regardless, for every session.

    The sequence below is `remove_github_repo`'s purge dance, in the same order, plus what that dance
    never had to handle: three kinds of "stop" this function can only ASK for, never force —
    `request_stop` on a running session only signals it (the run itself is not awaited, so
    `_await_session_stopped` polls for it to actually leave the engine), `ProcessManager.stop` cannot
    even signal a dev-environment process (no in-memory handle — see `Database.OUTLIVING_KINDS`), and
    an autopilot shift can be caught mid-start (`_autopilot_tasks[pid] is None` — reserved, not yet a
    real task). Each one refuses the whole reset rather than guess that it worked; a reset landing in
    any of those three windows would otherwise delete files or rows a still-live writer is using, or
    — for the reflection task tail-called by a run just before it returns — actually RE-CREATE the
    very background task `cancel_project_background` was supposed to have already closed out. Nothing
    is DEQUEUED (`Engine.remove`) until after that wait confirms no refusal is coming, either — a
    refusal must mean nothing irreversible happened, and `remove()` on a merely queued session
    permanently deletes its `queue_item` row with nothing to rehydrate it on restart. That endpoint is
    deliberately NOT reused here: it drops the repo link, and its `purge_repo_state` ends in
    `delete_project`, whose last statement removes the `projects` row.

    (`_autopilot_tasks` and `_autopilot_logs` are module globals declared further down this file;
    they are read here at call time.)
    """
    from glyph.persistence import reset as reset_mod
    if (refused := _refuse_hidden_project(project_id)) is not None:
        return refused
    # The project id comes straight off the URL; `_clear_project_dir` does no confinement on the path
    # it is handed, so nothing below may compose a path from `project_id` until it is confirmed to
    # name a real, DB-known project.
    if await app.state.db.get_project(project_id) is None:
        return {"ok": False, "error": "no such project"}

    # 1. A live autopilot loop holds this project's ledger path and would re-create the very
    #    directory and rows we are about to delete. `_start_autopilot_shift` reserves the slot with
    #    `None` SYNCHRONOUSLY, before its own first `await` — landing here while it's still `None`
    #    means a start is genuinely in flight, not that there's "nothing to cancel". Popping that
    #    reservation would let the in-flight start finish after us and hand the wiped project a live
    #    autopilot task, so this refuses instead of guessing whether it will finish, fail, or hang.
    if project_id in _autopilot_tasks:
        task = _autopilot_tasks[project_id]
        if task is None:
            return {"ok": False,
                    "error": "an autopilot shift is starting for this project — try again shortly"}
        _autopilot_tasks.pop(project_id, None)
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass

    # 2. Stop the OS processes before their rows go. `ProcessManager.stop` returns False, sending NO
    #    signal, when it has no in-memory handle for the id — always true for the `kind="tmux"` and
    #    `kind="compose"` rows `devenv/runner.py` creates. `Database.OUTLIVING_KINDS`'s own docstring
    #    warns about exactly this: a live environment that reads "stopped" and can never be stopped
    #    again. Losing the handle to something still running must not be reported as success.
    pm = getattr(app.state, "process_manager", None)
    unstoppable: list[str] = []
    if pm is not None:
        for row in (await pm.list()).get("running", []):
            if row.get("project_id") == project_id and not await pm.stop(row["id"]):
                unstoppable.append(row["id"])
    if unstoppable:
        return {"ok": False,
                "error": (f"still running (could not be stopped): {', '.join(unstoppable)} — if any "
                          f"of these is a dev environment (tmux/compose), stop it first with "
                          f"POST /api/projects/{project_id}/devenv/stop, then try the reset again")}

    # 3. Signal the run in flight and CONFIRM it actually left before doing anything else:
    #    `request_stop` only sets a flag the run checks at its own loop boundaries, so it is not proof
    #    by itself. A run still executing right through step 4 can write into `project_dir` up until
    #    the moment it's deleted — and its own tail (`_schedule_reflection`, called before `_run`
    #    returns) would create a BRAND NEW background task after step 4 already ran, re-arming the
    #    very thing it just cancelled. Nothing is dequeued yet: `remove()` on a merely PENDING session
    #    is not a no-op like it is for the running one — it permanently deletes that session's
    #    `queue_item` row — and doing that before this wait risked destroying a queued session's work
    #    for a reset that then refused anyway. A refusal must mean nothing irreversible happened.
    eng = getattr(app.state, "engine", None)
    if eng is not None:
        _asked = eng.project_session_ids(project_id)
        _stamps_before = dict(getattr(eng, "_stop_requested", {}) or {})
        for sid in _asked:
            eng.request_stop(sid)

        still_running = await _await_session_stopped(eng, project_id)
        if still_running:
            # Nothing irreversible may have happened — and a Stop is stamped: left in place, every plan
            # run still queued in this project would end the moment the worker reached it.
            stamps = getattr(eng, "_stop_requested", None)
            if stamps is not None:
                for sid in _asked:
                    if sid in _stamps_before:
                        stamps[sid] = _stamps_before[sid]
                    else:
                        stamps.pop(sid, None)
            return {"ok": False, "error": f"still running: {still_running}"}

        # Only now — CONFIRMED nothing of this project is executing — is it safe to dequeue what's
        # left. In ONE call, not a loop over `Engine.remove`: that awaits `db.delete_queue_item`
        # between one session and the next, and the project's worker re-checks its queue predicate every
        # time it acquires `_cond`, so a worker freed by another project's run finishing could pop
        # the next pending item during that await and hand it to `_run` — which begins by discarding
        # the very stop flag set a few lines above. The confirmation would then be stale inside this
        # endpoint's own window, and step 5 would empty the directory under a live run.
        # `remove_project_pending` takes them all out of `_pending` under a single lock with no await
        # in between, so nothing is left for the worker to promote. The session that WAS running, if
        # any, already vacated `_running` and had its `queue_item` row deleted by the worker itself.
        await eng.remove_project_pending(project_id)

        # 4. A session already off the queue can still have a background reflection task writing
        #    MEMORY.md / skills/<name>/SKILL.md into this project's directory. `request_stop` does
        #    nothing to it — only cancelling and awaiting the task itself makes it safe to delete
        #    those files next.
        await eng.cancel_project_background(project_id)

    # 5. Only now — every live writer CONFIRMED stopped, not merely asked to — is it safe to clear
    #    the rows and files.
    summary = await reset_mod.reset_project_state(
        app.state.db, project_id, project_dir(project_id))

    _autopilot_logs.pop(project_id, None)
    from glyph.persistence import initiative_shots
    initiative_shots.delete_shots(f"__reference__{project_id}")            # the gauntlet's quality
    initiative_shots.delete_shots(f"__reference__{project_id}__staging")   # bar, whose row just went

    failed = summary.get("failed") or []
    if failed:
        # The DB rows are already gone by this point — `reset_project_state` clears them before it
        # ever touches the directory — so there is no undoing that half. But the response must not
        # call this a success when part of the directory refused to clear: under-reporting `removed`
        # is fine, implying the whole thing worked when it didn't is exactly what this must not do.
        return {"ok": False, "error": f"could not remove: {', '.join(failed)}", **summary}
    return {"ok": True, **summary}


# ---- parts ----------------------------------------------------------------
# A part is one repository of a multi-repo solution. Unlike a component (which lives in the user's
# repo because a boundary must be reviewable in a PR), a part is an observation about THIS machine —
# which checkouts make up the product — so it lives in the database, like github_repos.
class PartCreate(BaseModel):
    name: str
    root_dir: str
    kind: str = ""
    repo_slug: str | None = None


class PartPatch(BaseModel):
    name: str | None = None
    root_dir: str | None = None
    kind: str | None = None
    repo_slug: str | None = None
    is_default: bool | None = None


def _part_root(raw: str | None) -> tuple[str, str]:
    """Resolve a part's root to an absolute path WITHOUT creating it, and refuse one that isn't
    there. Returns (root, error).

    _normalize_working_dir — right for a session or a project, which may legitimately be a folder
    Glyph makes — calls os.makedirs, so adding a part with a mistyped path used to return ok:True
    and conjure an empty directory. The scan's `os.path.isdir` guard, written to require "two parts
    with existing directories", could then never reject it: the mistyped repo passed, contributed
    nothing, appeared in no gap report, and vanished from the map in silence. A part is by
    definition an existing checkout, so the only honest answer to a path that isn't one is no."""
    root = config.resolve_working_dir(raw or "") or ""
    if not root:
        return "", "a part needs a directory"
    if not os.path.isdir(root):
        return "", f"no directory at {root} — a part is an existing checkout, not one Glyph creates"
    return root, ""


@app.get("/api/projects/{project_id}/parts")
async def list_parts(project_id: str):
    return {"parts": await app.state.db.list_parts(project_id)}


@app.post("/api/projects/{project_id}/parts/scan")
async def scan_part_repositories(project_id: str):
    """Suggest repositories below the project's existing root; never adopt or modify them."""
    from glyph.github.manager import parse_repo_url
    from glyph.parts_scan import scan_repositories

    project = await app.state.db.get_project(project_id)
    if project is None:
        return {"ok": False, "root_dir": "", "repositories": [], "errors": [],
                "error": "no such project"}
    parts = await app.state.db.list_parts(project_id)
    known_owners: set[str] = set()
    for owner_key, record in (LLM_SETTINGS.get("github_apps") or {}).items():
        if owner_key:
            known_owners.add(str(owner_key).strip().lower())
        if isinstance(record, dict) and record.get("owner"):
            known_owners.add(str(record["owner"]).strip().lower())
    for repo in await app.state.db.list_github_repos():
        owner = parse_repo_url(repo.get("url") or "")[0]
        if owner:
            known_owners.add(owner.lower())
        elif "__" in str(repo.get("slug") or ""):
            known_owners.add(str(repo["slug"]).split("__", 1)[0].lower())
    return await asyncio.to_thread(
        scan_repositories, project.get("root_dir") or "", parts, known_owners=known_owners)


@app.post("/api/projects/{project_id}/parts")
async def add_part(project_id: str, body: PartCreate):
    root, err = _part_root(body.root_dir)
    if err:
        return {"ok": False, "error": err}
    name = body.name.strip()
    # Two parts sharing a name collapse to one entry wherever parts are keyed by name (the
    # integration scan builds its roots dict that way) — a repository would silently vanish with
    # nothing reported. Reject it here, where part identity is owned, rather than downstream.
    existing = await app.state.db.list_parts(project_id)
    if any(str(p["name"]).strip().lower() == name.lower() for p in existing):
        return {"ok": False, "error": f"a part named {name!r} already exists in this project"}
    pid = await app.state.db.create_part(project_id, name, root,
                                         kind=body.kind, repo_slug=body.repo_slug)
    return {"ok": True, "part": await app.state.db.get_part(pid)}


@app.patch("/api/projects/{project_id}/parts/{part_id}")
async def patch_part(project_id: str, part_id: str, body: PartPatch):
    part = await app.state.db.get_part(part_id)
    if not part or part["project_id"] != project_id:
        return {"ok": False, "error": "no such part in this project"}
    fields = body.model_dump(exclude_none=True)
    if "root_dir" in fields:
        root, err = _part_root(fields["root_dir"])
        if err:
            return {"ok": False, "error": err}
        fields["root_dir"] = root
    if "name" in fields:
        name = fields["name"].strip()
        existing = await app.state.db.list_parts(project_id)
        if any(str(p["name"]).strip().lower() == name.lower() and p["id"] != part_id for p in existing):
            return {"ok": False, "error": f"a part named {name!r} already exists in this project"}
        fields["name"] = name
    make_default = fields.pop("is_default", False)
    await app.state.db.patch_part(part_id, **fields)
    if make_default:
        await app.state.db.set_default_part(project_id, part_id)
    return {"ok": True, "parts": await app.state.db.list_parts(project_id)}


@app.delete("/api/projects/{project_id}/parts/{part_id}")
async def delete_part(project_id: str, part_id: str):
    part = await app.state.db.get_part(part_id)
    if not part or part["project_id"] != project_id:
        return {"ok": False, "error": "no such part in this project"}
    await app.state.db.delete_part(part_id)
    return {"ok": True, "parts": await app.state.db.list_parts(project_id)}


# ---- orientation ------------------------------------------------------------
# What a part's repository turned out to be. An observation, so it lives in Glyph's own project data
# dir and never dirties the user's checkout. Written by hand today; a diagnostic run writes it later.
class OrientationBody(BaseModel):
    path_prefixes: list[dict] = []
    build_dirs: list[str] = []
    own_hosts: list[str] = []
    evidence: list[dict] = []          # [{"path": "routes/api.php"}] — the server hashes it
    note: str = ""


def _orientation_view(project_id: str, part: dict) -> dict:
    from glyph.improve.diagnose import queued_parts
    from glyph.knowledge.orientation import OrientationStore, stale_evidence
    o = OrientationStore(project_dir(project_id)).get(part["name"])
    if o is None:
        # Three situations used to render as the same blank card: never scanned, scanned and found
        # nothing to explain, and left over because `MAX_PER_SCAN` was already spent on other parts.
        # Only the middle one writes a row, so the other two were indistinguishable — and the last
        # scan's own explanation lived in a narration feed that trims to 80 lines, which the runs it
        # had just started promptly filled. `deferred` separates them.
        #
        # It is not a queue and must not be worded as one anywhere it surfaces: nothing runs on its
        # own, and the next Scan press is what picks the part up.
        return {"ok": True, "orientation": None, "stale": [],
                "deferred": part["name"] in queued_parts(project_dir(project_id))}
    stale = [e.path for e in stale_evidence(o, part["root_dir"])]
    return {"ok": True, "orientation": o.to_dict(), "stale": stale, "deferred": False}


@app.post("/api/projects/{project_id}/parts/link-repos")
async def link_part_repos(project_id: str):
    """Adopt each part as the GitHub repository it already is.

    Reads every part's own `origin` and registers the repository pointing at THAT folder — no
    clone, so the user works in one copy and so does Glyph. Local only: reading a remote and an
    existing ref touches no network and publishes nothing, and everything this unlocks (issues,
    pull requests, comments) keeps the approval gates it already had.

    Reports every part rather than only the successes: a part with no GitHub remote is an ordinary
    outcome — on a real solution one part is a site nobody has pushed anywhere — and the caller
    needs to show which ones were linked instead of leaving it to be inferred from silence."""
    from glyph.github.link import link_project_parts
    try:
        res = await link_project_parts(app.state.db, _repo_manager(), project_id)
    except Exception as exc:                        # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}",
                "linked": {}, "already": [], "no_remote": [], "missing": []}
    return {"ok": True, **res}


@app.get("/api/projects/{project_id}/parts/{part_id}/orientation")
async def get_orientation(project_id: str, part_id: str):
    part = await app.state.db.get_part(part_id)
    if not part or part["project_id"] != project_id:
        return {"ok": False, "error": "no such part in this project", "orientation": None, "stale": []}
    return _orientation_view(project_id, part)


@app.put("/api/projects/{project_id}/parts/{part_id}/orientation")
async def put_orientation(project_id: str, part_id: str, body: OrientationBody):
    from glyph.knowledge.orientation import Orientation, OrientationStore, confine_evidence
    part = await app.state.db.get_part(part_id)
    if not part or part["project_id"] != project_id:
        return {"ok": False, "error": "no such part in this project", "orientation": None, "stale": []}
    # One implementation, two callers: `save_orientation` (the diagnostic run's tool) confines
    # evidence exactly the same way, and a second copy of a fix that closed a real traversal hole is
    # a copy that can drift. See confine_evidence's docstring for why require_readable differs here.
    evidence, err = confine_evidence(part["root_dir"],
                                     [str(e.get("path") or "") for e in body.evidence])
    if err:
        return {"ok": False, "error": err, "orientation": None, "stale": []}
    # A human editing through this endpoint is DECLARING, and a declaration is finished by
    # definition — including one that edits a derived orientation, which it thereby adopts.
    OrientationStore(project_dir(project_id)).save(Orientation(
        part=part["name"], path_prefixes=body.path_prefixes, build_dirs=body.build_dirs,
        own_hosts=body.own_hosts, evidence=evidence, note=body.note, source="declared",
        complete=True))
    return _orientation_view(project_id, part)


@app.delete("/api/projects/{project_id}/parts/{part_id}/orientation")
async def delete_orientation(project_id: str, part_id: str):
    """Forget what Glyph recorded about ONE part's repository, leaving the part itself alone.

    The cheap, targeted undo for a claim that should not be there. Editing does not cover it: a
    wrong prefix can be corrected, but an orientation that should never have been written is only
    fixed by removing it — and `OrientationStore.delete` has existed with no caller until now. The
    project-wide reset is the blunt instrument; this is the scalpel.

    No `source == "declared"` guard: `reset_project_state`/`_clear_project_dir` already discard a
    declared orientation right along with a derived one when the whole project is reset (nothing in
    `clear_project_learning` treats `orientation.json` specially), so a per-part Forget that refused
    the same thing would be a stricter, inconsistent promise the coarser reset does not keep. The
    caller is a human clicking a confirming "Forget this orientation?" dialog, not an automated
    process — that confirmation is the safety net, not a source check here."""
    from glyph.knowledge.orientation import OrientationStore
    part = await app.state.db.get_part(part_id)
    if not part or part["project_id"] != project_id:
        return {"ok": False, "error": "no such part in this project",
                "orientation": None, "stale": []}
    OrientationStore(project_dir(project_id)).delete(part["name"])
    return _orientation_view(project_id, part)


# ---- integrations ---------------------------------------------------------
# The scan result is an OBSERVATION, so it lives in Glyph's own project data dir and never dirties
# the user's repositories. The reviewed manifest that belongs in the user's repo is a later
# sub-project.
def _integrations_path(project_id: str) -> str:
    return os.path.join(project_dir(project_id), "integrations_scan.json")


def _empty_scan() -> dict:
    return {"edges": [], "unchecked": {}, "skipped": [], "parts": [], "counts": {}}


def _stored_scan(project_id: str) -> dict:
    """The last integration scan as it was left on disk, or an empty one.

    A project that never ran a scan is not an error for every reader: `candidate_names`
    (journeys/candidates.py) only ever NARROWS the set carrier discovery will consider, so an
    absent scan costs a hint, not the capability."""
    try:
        with open(_integrations_path(project_id), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return _empty_scan()


@app.get("/api/projects/{project_id}/integrations")
async def get_integrations(project_id: str):
    # The diagnosis's feed rides along here for the same reason every other in-memory progress log
    # does (capabilities, autopilot): the socket has no replay, so a reload mid-run would otherwise
    # show an empty pane.
    from glyph.improve.diagnose import log_lines
    try:
        with open(_integrations_path(project_id), encoding="utf-8") as fh:
            return {"ok": True, **json.load(fh), "diagnose_log": log_lines(project_id)}
    except (OSError, json.JSONDecodeError):
        return {"ok": True, **_empty_scan(), "diagnose_log": log_lines(project_id)}


# ---- the gap list ----------------------------------------------------------
def _gap_store(project_id: str):
    """The project's gap list, announcing each change so an open Overview refreshes in place."""
    from glyph.knowledge.gaps import GapStore
    return GapStore(project_dir(project_id),
                    on_change=lambda: hub.broadcast({"type": "gaps_updated",
                                                     "project_id": project_id}))


@app.get("/api/projects/{project_id}/gaps")
async def get_gaps(project_id: str, all: bool = False):
    """What Glyph could not do on its own for this project, in the fixed sentences code writes
    (`knowledge/gaps.py`). Read-only: a gap is resolved by the run that no longer meets it."""
    store = _gap_store(project_id)
    return {"ok": True, "open": [g.to_dict() for g in store.open()],
            "resolved": [g.to_dict() for g in store.resolved()] if all else []}


def _allow_live(project_id: str, allow_live: bool) -> None:
    """`--allow-live`: the person's own yes to start the project's services in their checkouts for
    test runs, given from the CLI — remembered with that source, like an answer in a conversation."""
    if allow_live:
        from glyph.knowledge.project_facts import ProjectFacts
        from glyph.whole.ask import allow_live
        allow_live(ProjectFacts(project_dir(project_id)), "said with `glyph system --allow-live`")


@app.post("/api/projects/{project_id}/whole/check")
async def whole_check(project_id: str, allow_live: bool = False):
    """Start every repository together for a test, report each one's state, stop them all. Nobody
    is asked from here: a part that will not start is left out this time, and the result says so;
    without the person's yes to start things in their checkouts, nothing starts."""
    from glyph.tools.whole_system import run_check
    _allow_live(project_id, allow_live)
    return await run_check(project_id, await _devenv_parts(project_id),
                           project_dir=project_dir(project_id), asker=None,
                           on_gaps_change=lambda: hub.broadcast({"type": "gaps_updated",
                                                                 "project_id": project_id}))


@app.post("/api/projects/{project_id}/whole/seams")
async def whole_seams(project_id: str, allow_live: bool = False):
    """Run every declared seam test with its producer up and then stopped; name each changed seam no
    test crosses. Nobody is asked from here."""
    from glyph.tools.whole_system import run_seams
    _allow_live(project_id, allow_live)
    return await run_seams(project_id, await _devenv_parts(project_id),
                           project_dir=project_dir(project_id), asker=None,
                           line=await _work_branch(project_id),
                           on_gaps_change=lambda: hub.broadcast({"type": "gaps_updated",
                                                                 "project_id": project_id}))


@app.post("/api/projects/{project_id}/whole/order")
async def whole_order(project_id: str):
    """Order this project's cross-repository change and check every intermediate state by running
    it. Informational: it never merges, pushes or delivers. Nobody is asked from here."""
    from glyph.tools.whole_system import run_order
    return await run_order(project_id, await _devenv_parts(project_id),
                           project_dir=project_dir(project_id),
                           line=await _work_branch(project_id),
                           on_gaps_change=lambda: hub.broadcast({"type": "gaps_updated",
                                                                 "project_id": project_id}))


@app.get("/api/projects/{project_id}/whole/order")
async def whole_order_record(project_id: str):
    """The last order check, read from its record, and whether a part has moved since (`status`)."""
    from glyph.tools.whole_system import order_record
    record = await order_record(project_id, await _devenv_parts(project_id),
                                project_dir=project_dir(project_id))
    if record is None:
        return {"ok": True, "record": None}
    return {"ok": True, "record": record}


@app.post("/api/projects/{project_id}/integrations/scan")
async def run_integration_scan(project_id: str):
    from glyph.improve.integration_scan import scan
    parts = await app.state.db.list_parts(project_id)
    roots = {p["name"]: p["root_dir"] for p in parts
             if (p["root_dir"] or "") and os.path.isdir(p["root_dir"])}
    if len(roots) < 2:
        return {"ok": False, "error": "a scan needs at least two parts with existing directories",
                **_empty_scan()}
    # Each extractor is already guarded individually so one failure costs its own evidence and not
    # the scan; this is the backstop for everything around them, so a bug here is an error the user
    # can read rather than a 500 that discards the whole result.
    from glyph.knowledge.orientation import OrientationStore
    orientation = OrientationStore(project_dir(project_id)).load()
    try:
        result = await asyncio.to_thread(lambda: scan(roots, orientation=orientation))
    except Exception as exc:                        # noqa: BLE001
        return {"ok": False, "error": f"the scan failed: {type(exc).__name__}: {exc}",
                **_empty_scan()}
    from glyph.improve import diagnose
    diagnose.publish_scan(project_dir(project_id), project_id, result, hub.broadcast)
    # The diagnosis is triggered HERE — by a scan the user started, and only there. Best-effort: a
    # dispatch that fails must not turn a finished scan into an error the user reads as "the scan
    # failed". `app.state.engine` is absent before startup finishes and in tests that call this
    # endpoint directly.
    try:
        await diagnose.maybe_diagnose(app.state.db, getattr(app.state, "engine", None),
                                      project_id, result,
                                      project_dir_path=project_dir(project_id),
                                      broadcast=hub.broadcast)
    except Exception as exc:                        # noqa: BLE001
        print(f"Glyph: diagnosis not started: {type(exc).__name__}: {exc}")
    return {"ok": True, **result}


# ---- sessions -------------------------------------------------------------
class SessionCreate(BaseModel):
    title: str = "New session"
    part_id: str | None = None


class SessionPatch(BaseModel):
    pinned: bool | None = None
    title: str | None = None
    category: str | None = None
    working_dir: str | None = None
    model: str | None = None         # "<server id>::<model id>"; "" = follow the default
    worker_model: str | None = None  # "<server id>::<model id>"; "" = follow Settings; "same" = match main
    worker_reasoning_effort: str | None = None  # "" = follow Settings/orchestrator; off|low|medium|high
    done: bool | None = None         # the person is finished with the chat (not the run status 'done')


class TaskCreate(BaseModel):
    text: str
    think: bool = True
    deep_research: bool = False
    depth: str = "grundig"
    verify: bool = True
    area_id: str | None = None
    force_skill: str | None = None
    attachments: list[str] = []
    reasoning_effort: str = ""


def effort_from_task(think: bool, reasoning_effort: str) -> str:
    """Reconcile the legacy `think` boolean with the effort level.

    `think` is public API — the Electron app and `./glyph chat` still send it — so
    think=False keeps meaning "do not think" by mapping to `off`. An explicit level always
    wins; think=True means "no opinion", not "medium"."""
    from glyph.agent.effort import normalize_effort
    level = normalize_effort(reasoning_effort)
    if level:
        return level
    return "off" if not think else ""


async def _as_open_chat(row: dict) -> dict:
    """A chat as the open list serves it: the session row with its project's name and hidden flag
    (`Database.get_open_chat`'s shape), and `needs_you`. The ONE shape the list endpoints and the
    `open_chat_added` event share."""
    return {**row, "needs_you": await _needs_you(row["id"])}


async def _open_chat(session_id: str) -> dict | None:
    row = await app.state.db.get_open_chat(session_id)
    return await _as_open_chat(row) if row else None


async def _broadcast_open_chat_added(session_id: str) -> None:
    chat = await _open_chat(session_id)
    if chat:
        hub.broadcast({"type": "open_chat_added", "chat": chat})


def _broadcast_open_chat_removed(session_id: str) -> None:
    hub.broadcast({"type": "open_chat_removed", "session_id": session_id})


async def _reopen_chat(session_id: str) -> None:
    """The person takes a done chat up again. Listed too, so a chat put away before it was ever in
    the list (a Glyph chat marked done from its project) is in it now, as the event says."""
    await app.state.db.set_session_done(session_id, False)
    await app.state.db.mark_listed(session_id)
    await _broadcast_open_chat_added(session_id)


@app.get("/api/sessions")
async def list_chats(state: str = "", limit: int = 50, offset: int = 0):
    """The chats across every project: `state=open` the person's list, `state=done` the ones put
    away, newest done first, a page at a time."""
    db = app.state.db
    if state == "open":
        rows = await db.list_open_sessions()
    elif state == "done":
        rows = await db.list_done_sessions(limit=max(1, min(limit, 200)), offset=max(0, offset))
    else:
        return JSONResponse({"error": "state must be open or done"}, status_code=400)
    return [await _as_open_chat(r) for r in rows]


@app.get("/api/projects/{project_id}/sessions")
async def list_sessions(project_id: str):
    """The project's sessions, each with `needs_you`: how many prompts wait on the person there —
    the same count the pending endpoint serves, so a background session's mark is true on load."""
    return [{**s, "needs_you": await _needs_you(s["id"])}
            for s in await app.state.db.list_sessions(project_id)]


@app.post("/api/projects/{project_id}/sessions")
async def create_session(project_id: str, body: SessionCreate):
    sid = uuid.uuid4().hex
    # A part_id belonging to another project must not be recorded: resolve_part_dir already ignores
    # it when picking the working dir, so storing it would leave the session claiming a repository
    # it does not actually work in.
    part_id = body.part_id or None
    if part_id:
        part = await app.state.db.get_part(part_id)
        if not part or part["project_id"] != project_id:
            part_id = None
    await app.state.db.create_session(sid, project_id, body.title, part_id=part_id,
                                      started_by="person", listed=True)
    if project_id == config.NO_PROJECT_ID:
        # Its own folder, never a shared one: not DEFAULT_WORKSPACE, where every folderless run works.
        wd = os.path.abspath(os.path.join(config.CHATS_DIR, sid))
        os.makedirs(wd, exist_ok=True)
        await app.state.db.set_session_working_dir(sid, wd)
    else:
        await _inherit_project_root(app.state.db, sid, project_id, part_id)
    sess = await app.state.db.get_session(sid)
    await _broadcast_open_chat_added(sid)
    return {"id": sid, "project_id": project_id, "title": body.title,
            "status": "idle", "working_dir": (sess or {}).get("working_dir", "")}


def _normalize_working_dir(wd: str | None) -> str | None:
    """Make a session working dir an ABSOLUTE path so the files/shell/python confinement gates work.
    A bare name or relative path (e.g. 'diablo-uo') would otherwise resolve against the backend's cwd —
    inside Glyph itself — so every project write looks 'outside the project' and gets needlessly gated
    (and rejected). None → None (no change); '' → '' (no folder, engine default applies); '~' is
    expanded; a relative path resolves under the user's home; the folder is created.
    Shares its path-resolution logic with glyph.config.resolve_working_dir (also used by the
    `brief` tool) so the two never diverge."""
    if wd is None:
        return None
    wd = config.resolve_working_dir(wd)
    if not wd:
        return ""
    try:
        os.makedirs(wd, exist_ok=True)
    except OSError:
        pass
    return wd


async def _inherit_project_root(db, session_id: str, project_id: str,
                                part_id: str | None = None) -> None:
    """A new session with no working dir inherits its PART's root — falling back to the default
    part, and then to the project's own root_dir for a project that has no parts."""
    root = await db.resolve_part_dir(project_id, part_id)
    if root:
        await db.set_session_working_dir(session_id, root)


async def _session_model_refusal(ref: str) -> str:
    """Why `ref` cannot be a session's model, or '' when the server lists it. Only a qualified
    "<server id>::<model id>" is accepted: a bare model id could be on any server."""
    server_id, sep, model_id = ref.partition("::")
    servers = model_servers.servers_from_settings(LLM_SETTINGS)
    listing = {s.id: s for s in await model_servers.list_chat_models(servers)}
    s = listing.get(server_id) if sep and model_id else None
    if s is None:
        return f"unknown model server in {ref!r}; use <server>::<model>"
    if not s.reachable:
        return f"could not reach {s.name}"
    if not any(m.id == model_id for m in s.models):
        return f"{model_id} is not listed on {s.name}"
    return ""


@app.patch("/api/sessions/{session_id}")
async def patch_session(session_id: str, body: SessionPatch):
    from glyph.agent.run_models import WORKER_SAME
    model_ref = None
    if body.model is not None:
        # Checked before any write: a refused choice must leave the whole patch unapplied.
        model_ref = body.model.strip()
        if model_ref:
            err = await _session_model_refusal(model_ref)
            if err:
                return JSONResponse({"error": err}, status_code=400)
    worker_ref = None
    if body.worker_model is not None:
        worker_ref = body.worker_model.strip()
        if worker_ref and worker_ref != WORKER_SAME:
            err = await _session_model_refusal(worker_ref)
            if err:
                return JSONResponse({"error": err}, status_code=400)
    session = await app.state.db.get_session(session_id) if body.done is not None else None
    if body.done:
        if (session or {}).get("status") in ("running", "queued"):
            return JSONResponse({"error": "Stop it first"}, status_code=409)
        if await _needs_you(session_id) > 0:
            return JSONResponse({"error": "It is waiting on you"}, status_code=409)
    if body.pinned is not None:
        await app.state.db.set_session_pinned(session_id, body.pinned)
    if body.title is not None:
        await app.state.db.set_session_title(session_id, body.title)
    if body.category is not None:
        await app.state.db.set_session_category(session_id, body.category)
    normalized_wd = None
    if body.working_dir is not None:
        normalized_wd = _normalize_working_dir(body.working_dir)
        await app.state.db.set_session_working_dir(session_id, normalized_wd)
    if model_ref is not None:
        await app.state.db.set_session_model(session_id, model_ref)
    if worker_ref is not None:
        await app.state.db.set_session_worker_model(session_id, worker_ref)
    if body.worker_reasoning_effort is not None:
        from glyph.agent.effort import normalize_effort
        await app.state.db.set_session_worker_reasoning_effort(
            session_id, normalize_effort(body.worker_reasoning_effort)
        )
    if session and body.done:
        await app.state.db.set_session_done(session_id, True)
        _broadcast_open_chat_removed(session_id)
    elif session and body.done is False and session.get("done_at"):
        await _reopen_chat(session_id)        # not done: nothing to reopen, nothing to announce
    return {"ok": True, "working_dir": normalized_wd}


@app.delete("/api/sessions/{session_id}")
async def delete_session(session_id: str):
    if not _SESSION_ID_RE.fullmatch(session_id or ""):
        return JSONResponse({"error": "Invalid session ID"}, status_code=400)
    await app.state.engine.remove(session_id)  # drop it from the live queue if pending
    # ...and any standing "pause after this task" for it. A request for a session that no longer
    # exists can never be honoured or cancelled, and it would sit in every queue snapshot.
    await app.state.engine.disarm_pause_after_task(session_id)
    # ...and any sudo/ssh password held for it. They live in RAM for the session's lifetime; this
    # is where that lifetime ends, and nothing else would ever drop them before a restart.
    app.state.engine.forget_sudo(session_id)
    # ...and the apps the person allowed Glyph to operate in it (computer use: grants live in memory,
    # per conversation, and end with it).
    if computer_controller is not None:
        computer_controller.forget(session_id)
    session = await app.state.db.get_session(session_id)
    await app.state.db.delete_session(session_id)
    _broadcast_open_chat_removed(session_id)
    if session and session.get("project_id") == config.NO_PROJECT_ID:
        _remove_chat_folder(session_id, session.get("working_dir") or "")
    return {"ok": True}


def _remove_chat_folder(session_id: str, working_dir: str) -> None:
    """A No-project chat's folder is Glyph's (the person never chose it), so it goes with the chat
    — but only the very folder Glyph made for it, CHATS_DIR/<session id>, compared once links are
    resolved: a working dir the person pointed elsewhere, a link out of the chats folder, another
    chat's folder or the chats folder itself is never removed."""
    if not working_dir:
        return
    chats = os.path.realpath(config.CHATS_DIR)
    own = os.path.join(chats, session_id)
    target = os.path.realpath(working_dir)
    if target != own or os.path.dirname(target) != chats:
        return
    shutil.rmtree(target, ignore_errors=True)


# ---- project variables / secrets -----------------------------------------
class VarBody(BaseModel):
    key: str
    value: str
    secret: bool = False


@app.get("/api/projects/{project_id}/vars")
async def list_vars(project_id: str):
    vars = await app.state.db.list_project_vars(project_id)
    # never send secret values to the client
    return [{"key": v["key"], "secret": bool(v["secret"]),
             "value": "" if v["secret"] else v["value"]} for v in vars]


@app.put("/api/projects/{project_id}/vars")
async def set_var(project_id: str, body: VarBody):
    await app.state.db.set_project_var(project_id, body.key, body.value, body.secret)
    return {"ok": True}


@app.delete("/api/projects/{project_id}/vars/{key}")
async def delete_var(project_id: str, key: str):
    await app.state.db.delete_project_var(project_id, key)
    return {"ok": True}


# --- component boundaries -------------------------------------------------------------------------
# The component manifest lives in the USER'S REPO (docs/components/manifest.json) — a boundary is an
# architectural commitment that must be reviewable in a PR, so changing it is supposed to show up in
# `git status`. See knowledge/components.py for the full argument.

class ComponentEdit(BaseModel):
    name: str = ""
    purpose: str = ""
    paths: list[str] = []
    generated: list[str] = []
    depends_on: list[str] | None = None
    kind: str = ""


async def _component_state(project_id: str) -> tuple[str | None, list]:
    """The repository this project's component boundary map lives in, and what's in it.

    Resolved via `_project_repo_parts` — the one function every project-level (multi-repo-aware)
    endpoint asks 'what are this project's repositories', per its own docstring — instead of the
    bespoke `_improve_root` (project.root_dir, or a session's working_dir), which knows nothing about
    `parts` at all and would drift from it the moment the two disagree (root_dir normally mirrors the
    default part, but nothing enforces that outside the ordinary create/patch/delete-part paths).
    The boundary map itself stays a SINGLE repository's concern on purpose
    (docs/components/manifest.json lives inside ONE checkout, reviewed in that repo's own PRs — see the
    module comment above), so on a genuine multi-repo project this picks the first part — same
    repository `_improve_root` would ordinarily have named too, since that's the one root_dir mirrors."""
    from glyph.knowledge.components import ComponentStore
    parts = await _project_repo_parts(project_id)
    if not parts:
        return None, []
    root = parts[0].root_dir
    return root, ComponentStore(root).load()


def _component_view(root: str, components: list) -> dict:
    """Components + the deterministic boundary report. Everything here is LLM-free."""
    from glyph.knowledge.components import validate
    from glyph.improve.component_graph import analyse, scan_report
    report = validate(components)
    try:
        findings = [f.__dict__ for f in analyse(root, components)]
        coverage = scan_report(root, components)
    except Exception:                       # a boundary report must never take the panel down
        findings, coverage = [], {}
    return {"components": [c.to_dict() for c in components],
            "validation": report, "findings": findings, "coverage": coverage,
            "count": len(components)}


def _part_key(part) -> str:
    """How a part is named in a `by_part` answer."""
    return part.name or part.root_dir


@app.get("/api/projects/{project_id}/components")
async def get_components(project_id: str):
    """The map the edit routes act on (the first part's) at the top level, as always. On a project of
    several parts, every part's own map too: each part keeps its own manifest.json (written by hand
    or by a project build's components phase), and a list route that read only the first left the
    rest on disk and in nobody's view."""
    from glyph.knowledge.components import ComponentStore
    root, comps = await _component_state(project_id)
    if not root:
        return {"ok": False, "components": [], "error": "no project directory"}
    parts = await _project_repo_parts(project_id)
    if len(parts) <= 1:
        return {"ok": True, **_component_view(root, comps)}
    by_part = {}
    for part in parts:
        mine = comps if part.root_dir == root else ComponentStore(part.root_dir).load()
        if mine:
            by_part[_part_key(part)] = _component_view(part.root_dir, mine)
    return {"ok": True, **_component_view(root, comps), "by_part": by_part,
            "primary_part": _part_key(parts[0])}


def _save_components(root: str, components: list) -> dict:
    """Validate, then save. Errors block the write: an ambiguous or over-cap boundary map is worse
    than none, because enforcement downstream would be nondeterministic."""
    from glyph.knowledge.components import ComponentStore, validate
    report = validate(components)
    if report["errors"]:
        return {"ok": False, "error": "; ".join(report["errors"]), **_component_view(root, components)}
    ComponentStore(root).save(components)
    return {"ok": True, **_component_view(root, components)}


@app.post("/api/projects/{project_id}/components")
async def add_component(project_id: str, body: ComponentEdit):
    from glyph.knowledge.components import make_component
    root, comps = await _component_state(project_id)
    if not root:
        return {"ok": False, "error": "no project directory"}
    comp = make_component(body.name, purpose=body.purpose, paths=list(body.paths),
                          generated=list(body.generated),
                          depends_on=list(body.depends_on or []),
                          kind=body.kind or "normal", source="declared")
    return _save_components(root, [c for c in comps if c.id != comp.id] + [comp])


@app.patch("/api/projects/{project_id}/components/{comp_id}")
async def patch_component(project_id: str, comp_id: str, body: ComponentEdit):
    root, comps = await _component_state(project_id)
    if not root:
        return {"ok": False, "error": "no project directory"}
    for c in comps:
        if c.id == comp_id:
            if body.name:
                c.name = body.name
            c.purpose = body.purpose or c.purpose
            if body.paths:
                c.paths = list(body.paths)
            if body.generated:
                c.generated = list(body.generated)
            if body.depends_on is not None:
                c.depends_on = list(body.depends_on)
            if body.kind:
                c.kind = body.kind
            c.source = "declared"            # a human touched it — a re-inference must not undo that
    return _save_components(root, comps)


@app.delete("/api/projects/{project_id}/components/{comp_id}")
async def delete_component(project_id: str, comp_id: str):
    root, comps = await _component_state(project_id)
    if not root:
        return {"ok": False, "error": "no project directory"}
    remaining = [c for c in comps if c.id != comp_id]
    # drop dangling references too, or the map would fail its own validation on the next write
    for c in remaining:
        c.depends_on = [d for d in c.depends_on if d != comp_id]
    return _save_components(root, remaining)


@app.get("/api/projects/{project_id}/components/audit")
async def audit_components(project_id: str):
    """Split / merge / boundary-violation proposals, each carrying its evidence as numbers.
    Advisory tier by construction, so none of these can be auto-dispatched into a coding run."""
    from glyph.improve.component_audit import audit
    root, comps = await _component_state(project_id)
    if not root:
        return {"ok": False, "proposals": [], "error": "no project directory"}
    # Ask the one authority for the window a run would use, not a config default.
    limit = await resolve_context_window(LLM_SETTINGS.get("model", ""))
    try:
        found = audit(root, comps, context_limit=limit, project_dir=project_dir(project_id))
    except Exception as exc:
        return {"ok": False, "proposals": [], "error": str(exc)}
    return {"ok": True, "proposals": [p.to_dict() for p in found]}


@app.get("/api/projects/{project_id}/components/{comp_id}/contract")
async def get_component_contract(project_id: str, comp_id: str):
    from glyph.knowledge.contract_extract import extract
    root, comps = await _component_state(project_id)
    if not root:
        return {"ok": False, "error": "no project directory"}
    comp = next((c for c in comps if c.id == comp_id), None)
    if comp is None:
        return {"ok": False, "error": f"unknown component '{comp_id}'"}
    return {"ok": True, "contract": extract(root, comp).to_dict()}


class ImproveScan(BaseModel):
    categories: list[str]


class SweepMark(BaseModel):
    category: str
    #: Which repository — "" for a single-repository project (the only case that existed before
    #: parts did). A project with parts must name one; see improve_sweep.
    part: str = ""


class ImproveConfigPatch(BaseModel):
    category: str
    level: str


# The improve scanners (ruff/bandit/pip-audit) install alongside the server's own interpreter, so put
# that bin dir on PATH for every scan subprocess — otherwise the tools are silently unfound (and skipped)
# whenever the server was launched with a PATH that doesn't include its venv.
_SERVER_BIN = os.path.dirname(sys.executable)


async def _run_command(argv: list[str], cwd: str, timeout: float = 120) -> str:
    """Run a command and return its stdout. A non-zero exit returns a string-compatible
    `CommandFailed` marker carrying the status, so scanners can refuse to judge it while other
    callers retain the stdout behaviour. A SPAWN failure (missing binary, permission denied, ...)
    RAISES rather than returning "".

    This is the production `run_command` handed to `evaluate_fix` -> `sources.scan()`, and that
    path's entire "did anything actually verify the fix" guarantee depends on the raise:
    `scan()`'s `except Exception as exc: out.failed[category] = ...` is what tells "the scanner
    binary isn't even there" apart from "the scanner ran clean and found nothing" — see
    `sources.py`'s `ScanRun` docstring, which names the exact failure mode this closes: a fix
    getting certified though nothing ever looked. A prior revision routed this function through
    `_run_command_checked` (below), which swallows exactly that exception to return `(False, "")`;
    that silently turned "npm is missing" into "dependencies: 0 findings, ran successfully" for
    EVERY caller of `_run_command`, not just the sweep-marker diff `_run_command_checked` exists
    for. The two are independent on purpose now — a shared implementation makes the right failure
    behavior for one caller the wrong one for the other, and nothing but a falsely-certified fix
    would have noticed.

    A TIMEOUT is different from a spawn failure and does NOT raise: it returns `TimedOut`, a `str`
    subclass that IS empty. Every caller written against `-> str` is unaffected — it is falsy,
    equal to "", and supports every string operation — while `sources.scan()` can ask
    `isinstance(out, TimedOut)` and route the category to `failed`. Raising instead would have been
    correct for that one caller and wrong for the other ~forty, which is the mistake described
    above, in reverse."""
    from glyph.improve.sources import CommandFailed, TimedOut  # local, like other improve imports
    env = {**os.environ, "PATH": _SERVER_BIN + os.pathsep + os.environ.get("PATH", "")}
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        async with asyncio.timeout(timeout):
            out, _ = await proc.communicate()
    except asyncio.TimeoutError:
        try:
            proc.kill()
            await proc.wait()
        except Exception:
            pass
        return TimedOut()
    stdout = (out or b"").decode("utf-8", "replace")
    if proc.returncode != 0:
        return CommandFailed(stdout, proc.returncode)
    return stdout


async def _run_command_checked(argv: list[str], cwd: str, timeout: float = 120) -> tuple[bool, str]:
    """Like `_run_command`, but never raises and also reports whether the process actually exited
    zero — used by ALL FOUR of `_sweep_changed_files`'s git calls (`rev-parse --show-toplevel`,
    `rev-parse --verify`, `diff`, `ls-files`), not just `diff`/`ls-files` as an earlier revision of
    this comment claimed. `diff`/`ls-files` need the returncode to tell an empty, successful result
    apart from a failed one — a failed `git diff` must degrade the same as a bad commit, never read
    as "nothing changed" (see `_sweep_changed_files`'s docstring). The two `rev-parse` calls don't
    need the returncode (an empty stdout is already unambiguous for a bad EXIT CODE — no ref found
    and no output are the same thing), but they DO need the non-raising half: a SPAWN failure
    (`git` itself missing, a broken PATH) must degrade a marker the same as a bad ref, not raise out
    of `_sweep_changed_files` — which, unhandled, is an HTTP 500 on the interactive scan and a
    silent "skip the whole verifiable-category scan" inside autopilot's `refill()`'s pre-existing
    `except Exception: pass`. A feature whose job is "never suppress on a failure you didn't see"
    cannot itself go quiet on one.

    Deliberately NOT implemented by calling `_run_command` (see that function's docstring for why):
    this owns its own subprocess call and catches a spawn failure itself, rather than letting it
    propagate the way `_run_command` must."""
    env = {**os.environ, "PATH": _SERVER_BIN + os.pathsep + os.environ.get("PATH", "")}
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=cwd, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except Exception:
        return False, ""
    try:
        async with asyncio.timeout(timeout):
            out, _ = await proc.communicate()
    except asyncio.TimeoutError:
        try:
            proc.kill()
            await proc.wait()
        except Exception:
            pass
        return False, ""
    return proc.returncode == 0, (out or b"").decode("utf-8", "replace")


async def _improve_root(project_id: str) -> str | None:
    proj = await app.state.db.get_project(project_id)
    root = (proj or {}).get("root_dir") or ""
    if root:
        return root
    sessions = await app.state.db.list_sessions(project_id)
    for s in sessions:
        if s.get("working_dir"):
            return s["working_dir"]
    return None


async def _sweep_changed_files(markers: dict, targets: list[tuple[str, str]],
                               categories: set[str]) -> dict[tuple[str, str], set[str]]:
    """For each (part, STOCK category) marker among `categories`, resolved against the matching
    entry of `targets` (part name -> repository root; `("", root)` for a single-repository
    project), the files that count as "changed since" the marker's commit — the changed-file half
    of glyph.improve.sweeps.is_swept, computed here because sweeps.py runs no git itself. Findings in
    a file in this set are reported; findings in a file NOT in it are suppressed.

    A pair is OMITTED from the result entirely (not mapped to an empty set) whenever anything needed
    to answer safely fails: the marker's commit no longer resolves in ITS OWN part's repository (a
    rebased/GC'd sha — `git rev-parse --verify` fails silently), the repository's toplevel can't be
    determined, or a `git diff`/`git ls-files` call itself fails (an index lock, a timeout, a
    corrupted worktree — `_run_command_checked` is what lets this be told apart from a genuinely
    empty result). `is_swept` reads a missing entry as "unswept" and reports everything, which is the
    required degrade in every one of those cases — treating any of them as an empty "nothing to add"
    would instead suppress every finding in the category, the opposite of a refusal to judge.

    Two things this set must include beyond the raw `git diff --name-only <marker>` output:

    - UNTRACKED files. `git diff` never lists a file that was never committed — a module written
      after the sweep and left uncommitted (Glyph's own agents routinely leave exactly this) would
      otherwise read as "not in the diff", identically to a file untouched since the marker, and be
      suppressed though nobody has ever looked at it. Union in
      `git ls-files --others --exclude-standard`, which conveniently is ALREADY relative to the
      directory it's run from (unlike `git diff`, see below) so it needs no translation.
    - The SCANNED root may not be the repository root. `git diff --name-only` always reports paths
      relative to the repository's TOP LEVEL, regardless of the cwd it was run from, while a
      Finding's `file` (sources.py's `_rel`) is relative to the SCANNED directory — a monorepo part,
      or a session's `working_dir` one level inside the checkout. Compared directly, a path from
      `git diff` for a root scanned at `repo/backend` would never match a Finding's `backend/x.py`
      against the diff's `backend/x.py`... except when it WOULD spuriously fail to strip the
      `backend/` prefix, so every diffed path silently mismatches and every finding suppresses
      forever, the moment the scanned root isn't the repository root. `git rev-parse --show-toplevel`
      plus `os.path.relpath` rebases each diffed path onto the scanned root before it's added; a
      diffed path outside the scanned root is dropped (irrelevant to this project's findings, not a
      reason to suppress or un-suppress anything here).

    KNOWN LIMITATION, not fixed here: a SUBMODULE's contents cannot be resolved this way, and this
    is written down deliberately rather than left to be found later. `git diff --name-only` reports
    a change INSIDE a submodule as a change to the gitlink itself (the path `vendor`, not
    `vendor/lib.py`) — a modified file inside it is invisible to this diff. An untracked submodule
    (a nested `.git` never added as a real submodule) collapses to its own directory name in
    `git ls-files --others` (`vendor/`) rather than the files inside it, even though a scanner run
    against the parent root walks straight into it and finds real findings there. Either way, a
    finding whose `file` is INSIDE a submodule is never in `changed` and is suppressed once its
    category is swept, regardless of what changed inside that submodule afterward. Recursing into
    submodules (their own `git diff`/`git ls-files`, their own toplevel, their own suppressed-path
    bookkeeping) is its own piece of work and is intentionally out of scope for this fix."""
    roots = dict(targets)
    by_part: dict[str, list[tuple[str, object]]] = {}
    for (part, category), marker in markers.items():
        if category in categories:
            by_part.setdefault(part, []).append((category, marker))

    out: dict[tuple[str, str], set[str]] = {}
    for part, cat_markers in by_part.items():
        root = roots.get(part)
        if not root:
            continue
        # `_run_command_checked`, not `_run_command`: a SPAWN failure here (git missing, a broken
        # PATH) must degrade like a bad ref does, not raise past `_sweep_changed_files` into an
        # unhandled 500 on the interactive scan or a silently-caught "skip the whole verifiable
        # category" inside autopilot's refill(). The returncode half of the tuple is unused —
        # both a non-zero exit and a spawn failure already produce "" on the empty-string check.
        _, toplevel_out = await _run_command_checked(["git", "rev-parse", "--show-toplevel"], root)
        toplevel = toplevel_out.strip()
        if not toplevel:
            continue                          # can't safely rebase diffed paths — degrade, don't guess
        try:
            prefix = os.path.relpath(os.path.realpath(root), os.path.realpath(toplevel))
        except ValueError:
            continue
        prefix = "" if prefix in (".", "") else prefix.replace(os.sep, "/")
        untracked_ok, untracked_out = await _run_command_checked(
            ["git", "ls-files", "-z", "--others", "--exclude-standard"], root)
        if not untracked_ok:
            continue                          # can't be sure nothing new was added — degrade the repo
        untracked = _split_nul_paths(untracked_out)

        for category, marker in cat_markers:
            _, verified_out = await _run_command_checked(
                ["git", "rev-parse", "--verify", "--quiet", f"{marker.commit}^{{commit}}"], root)
            verified = verified_out.strip()
            if not verified:
                continue                      # a bad ref AND a spawn failure both land here as ""
            diff_ok, diff_out = await _run_command_checked(
                ["git", "diff", "-z", "--name-only", marker.commit], root)
            if not diff_ok:
                continue                      # a failed diff must degrade, not read as "nothing changed"
            changed = set(untracked)
            for line in _split_nul_paths(diff_out):
                if prefix:
                    pfx = prefix + "/"
                    if line.startswith(pfx):
                        changed.add(line[len(pfx):])
                    # else: the change is outside the scanned root — irrelevant to its findings
                else:
                    changed.add(line)
            out[(part, category)] = changed
    return out


def _split_nul_paths(out: str) -> list[str]:
    """Split `-z` output into paths. `git diff --name-only`/`git ls-files --others` QUOTE any path
    containing a non-ASCII byte, a `"`, or a `\\` — a Danish `mærke.py` comes back as the quoted, octal-escaped
    literal `"m\\303\\246rke.py"`, not the filename. Splitting plain newline
    output and adding that string verbatim can never match the real, unquoted `file` on a Finding
    (sources.py's `_rel` never quotes anything), so the file is suppressed — not because anyone
    checked it was unchanged, but because the two representations don't and can't agree. `-z`
    NUL-terminates each entry and disables quoting entirely (confirmed against a real git repo: a
    committed `mærke.py`, a `quote"file.py`), so splitting on the NUL byte gives the exact bytes `_rel`
    would also produce."""
    return [p for p in out.split("\x00") if p]


async def _area_root(project_id: str, area: str) -> tuple[str, str, dict | None]:
    """The repository an AREA lives in, the path inside it, and an error when it names none.

    `improve_review`, `improve_research` and `improve_usertest` read an area's code and summary.
    They resolved it against the project's single root, so on a multi-repo solution an area in one
    repository was looked up inside another — reading nothing, or worse, reading a same-named
    directory that belongs to a different repository entirely.

    A project-level area is `<part>/<path>` and therefore already says where it lives. An area
    naming no known part is REFUSED rather than resolved against an arbitrary one: the same rule
    the proposal endpoints follow, for the same reason — a wrong guess is invisible.

    An empty area is a question about the whole project, not a lookup, so it resolves to the first
    repository without complaint."""
    parts = await _project_repo_parts(project_id)
    if not parts:
        return "", "", {"ok": False, "error": "no project directory"}
    if not area:
        return str(parts[0].root_dir), "", None
    part, inner = _split_project_path(area, parts)
    if part is None:
        return "", "", {"ok": False, "error":
                        f"'{area}' does not name a repository of this project — "
                        "an area reads as <repository>/<path>"}
    return str(part.root_dir), inner, None


@dataclass
class _ProjectPart:
    """One repository of a (possibly multi-repository) project. `name` is `""` for the single-part
    case — every path helper below treats that as "no prefix". Formerly `PartAtlas`
    (knowledge/atlas_project.py, deleted with the rest of the Codebase Atlas); the multi-repository
    resolution itself was never atlas-specific, so it survives here without an `AtlasStore` to carry."""
    name: str
    root_dir: str


def _resolve_project_parts(parts: list[tuple[str, str]] | None, *,
                           fallback_root: str | None = None) -> list[_ProjectPart]:
    """Turn a project's raw (name, root_dir) part rows into `_ProjectPart` entries — filtering
    mirrors `build_workdir_note` in agent/engine.py, the sibling function that draws the same
    "0/1 parts vs. a real solution" line for the agent's working-directory note.

    THE SINGLE-PART RULE: a project with exactly one usable root — whether from a single registered
    part or from `fallback_root` — is returned as a single `_ProjectPart` with `name=""`. That keeps a
    single-repository project's paths byte-identical to a project with no `parts` concept at all:
    `_project_path("", p) == p` for every `p`. Only 2+ real parts are a genuine multi-repo solution
    whose paths need to say which repository they're in."""
    roots = [(str(n), str(r)) for n, r in (parts or []) if str(r or "").strip()]
    if not roots:
        if fallback_root:
            return [_ProjectPart("", fallback_root)]
        return []
    if len(roots) == 1:
        _name, root = roots[0]
        return [_ProjectPart("", root)]
    return [_ProjectPart(name, root) for name, root in roots]


def _project_path(part_name: str, path: str) -> str:
    """A part-local path, addressed at the project level: `<part>/<path>`. The single-part convention
    (`part_name == ""`) returns `path` unchanged."""
    if not part_name:
        return path
    return f"{part_name}/{path}" if path else part_name


def _split_project_path(path: str, parts: list[_ProjectPart]) -> tuple[_ProjectPart | None, str]:
    """Reverse of `_project_path`: which part a project-level path names, and the path inside it.
    Returns `(None, path)` when no part matches — a caller-facing error, not a fallback guess.

    The single-part case is handled first and does NOT split on "/": an in-part path can itself
    contain slashes (`backend/glyph/server.py`), and there is no part name to strip off."""
    if len(parts) == 1 and parts[0].name == "":
        return parts[0], path
    name, _, rest = path.partition("/")
    for p in parts:
        if p.name == name:
            return p, rest
    return None, path


async def _project_repo_parts(project_id: str) -> list[_ProjectPart]:
    """Every part of `project_id` as a `_ProjectPart` — one entry per repository. Falls back to
    `_improve_root` (this project's own root_dir, or a session's working_dir) when it has no
    registered parts at all, so a project that predates `parts` keeps resolving exactly as it always
    has. The one place every project-level (multi-repo-aware) endpoint asks 'what are this project's
    repositories', so they can't drift apart on the answer.

    Named `_project_atlas_parts` until the atlas it was written for was deleted; renamed here to stop
    claiming a relationship that no longer exists (`AtlasStore`, `knowledge/atlas_project.py`, is
    gone). Distinct from the older, unrelated `_project_parts` below (a simpler `(name, root)`
    tuple lookup with no single-part-rule dataclass) — the similar names are coincidental, not a
    shared history; do not merge them."""
    raw = [(str(p.get("name") or ""), str(p.get("root_dir") or ""))
           for p in await app.state.db.list_parts(project_id)]
    return _resolve_project_parts(raw, fallback_root=await _improve_root(project_id))


def _repo_lock(root: str):
    """The git lock of the repository at `root` — the one a run standing in that checkout holds for
    its whole length, so a route that writes there waits for the run, and one that writes to another
    repository does not. Every route that changes a checkout takes it; the multi-repo loops take
    each repository's in turn. (Was one engine-wide `git_lock`: a run in any project made every
    checkout wait.)"""
    return app.state.engine.repo_locks.for_root(root)


async def _devenv_parts(project_id: str) -> list[tuple[str, str]]:
    """This project's repositories, addressed the way `glyph.devenv.plan.resolve_project_plan` takes
    them: `(name, root_dir)` pairs. Goes through `_project_repo_parts` rather than a bespoke lookup
    — the same resolution (registered parts, or `_improve_root`'s fallback for a project that
    predates `parts`) every other multi-repo-aware endpoint already uses, so devenv can't drift from
    it on what "this project's repositories" means."""
    return [(p.name, p.root_dir) for p in await _project_repo_parts(project_id)]


async def _list_projects_for_mcp() -> list[dict]:
    """Every project, for MCP provisioning. Its own function so a test can replace it and so
    the two provisioning call sites (startup and reload) cannot drift apart."""
    return await app.state.db.list_projects()


async def _root_for_proposal(project_id: str, proposal) -> tuple[str | None, dict | None]:
    """The repository `proposal` must be acted on in, via `_root_for` (dispatch.py) — or an error dict
    to return as-is when there is none.

    A proposal can be about any part of a multi-repo project, so branching/diffing/merging/PR-ing it
    in the project's single root_dir risks doing it to the wrong repository. `_root_for` refuses to
    guess when the project has parts and the proposal doesn't say which one — that refusal must reach
    the user as a clear, actionable error, not silently fall through to the (wrong) default root.

    Kept distinct from the "no project directory" case (a project with genuinely no root anywhere):
    that is a different problem — there is nowhere to work at all — and collapsing the two messages
    would hide which one actually happened."""
    from glyph.improve.dispatch import _root_for
    root = await _root_for(app.state.db, project_id, proposal)
    if root:
        return root, None
    if await app.state.db.list_parts(project_id):
        return None, {"ok": False, "error": "this proposal doesn't say which repository it belongs "
                                             "to — a fresh scan will record it"}
    return None, {"ok": False, "error": "no project directory"}


@app.get("/api/projects/{project_id}/devenv")
async def devenv_status(project_id: str):
    from glyph.devenv.plan import resolve_project_plan
    from glyph.devenv.runner import environment_status
    # Same `start` the running-status path reports: `service_command` is what a service is actually
    # launched with (an in-container service execs into docker), so reporting the raw `s.start` here
    # gave one field two different shapes depending only on whether tmux happened to be installed.
    from glyph.devenv.tmux import service_command
    parts = await _devenv_parts(project_id)
    if not parts:
        return {"ok": False, "error": "no project directory", "services": []}
    if shutil.which("tmux") is None and not all(s.where == "app" for s in resolve_project_plan(parts)):
        # Can't ask tmux whether anything is running, but the plan itself is still useful to show.
        return {"ok": False, "error": "tmux is not installed — `brew install tmux` and try again",
                "running": False,
                "services": [{"name": s.name, "where": s.where,
                               "start": service_command(s), "state": "unknown"}
                             for s in resolve_project_plan(parts)]}
    return await environment_status(app.state.db, project_id, parts,
                                    run_command=_tmux_optional_run_command)


@app.post("/api/projects/{project_id}/devenv/start")
async def devenv_start(project_id: str):
    from glyph.devenv.plan import resolve_project_plan
    from glyph.devenv.runner import start_environment
    parts = await _devenv_parts(project_id)
    if not parts:
        return {"ok": False, "error": "no project directory"}
    if shutil.which("tmux") is None and not all(s.where == "app" for s in resolve_project_plan(parts)):
        return {"ok": False, "error": "tmux is not installed — `brew install tmux` and try again"}
    # The Start button is often the first thing that happens in a project that just became a Godot
    # project; only an agent run provisioned Fennara before, so readiness had no server to ask.
    await _godot_prov._ensure_provisioned(project_id)
    from glyph.improve.smoke import http_boot_smoke
    return await start_environment(app.state.db, project_id, parts,
                                   run_command=_tmux_optional_run_command, smoke=http_boot_smoke,
                                   fennara_status=_godot_editor._fennara_status_for(project_id))


@app.post("/api/projects/{project_id}/devenv/stop")
async def devenv_stop(project_id: str):
    from glyph.devenv.plan import resolve_project_plan
    from glyph.devenv.runner import stop_environment
    parts = await _devenv_parts(project_id)
    if not parts:
        return {"ok": False, "error": "no project directory"}
    if shutil.which("tmux") is None and not all(s.where == "app" for s in resolve_project_plan(parts)):
        return {"ok": False, "error": "tmux is not installed — `brew install tmux` and try again"}
    return await stop_environment(app.state.db, project_id, parts, run_command=_tmux_optional_run_command)


@app.get("/api/projects/{project_id}/devenv/services/{name}/output")
async def devenv_output(project_id: str, name: str):
    """`name` comes from the caller — the frontend's own last-known plan, which can be stale (a
    project that grew a second part since the tab was last loaded). Validating it against the
    CURRENT `resolve_project_plan` — the same one `start`/`stop`/`status` all address — is what
    keeps a name coined under an old, unqualified plan from silently capturing whatever window
    happens to sit at that name now, rather than being refused as the unknown service it is."""
    from glyph.devenv import tmux as _tmux
    from glyph.devenv.plan import resolve_project_plan
    from glyph.devenv.runner import window_target
    parts = await _devenv_parts(project_id)
    matched = next((s for s in resolve_project_plan(parts) if s.name == name), None)
    if not matched:
        return {"output": "", "error": "no such service"}
    # Never captured by the NAME. `name` is what `resolve_project_plan` minted, which is
    # `<part>/<service>` on any multi-part project — and tmux splits a target on the FIRST dot, so
    # `acme.example/dev` asks for pane `com/dev` and complains on stderr, which this contract
    # discards: an empty panel that reads as a service with nothing to say. `window_target` is the
    # one resolution the readiness poll and `journeys.collect` already share; this is not a second.
    session = _tmux.session_name(project_id)
    out = await _run_command(
        _tmux.capture_argv(session, await window_target(_run_command, session, name)), matched.root)
    return {"output": out}


@app.post("/api/projects/{project_id}/devenv/readme")
async def devenv_readme(project_id: str, body: dict):
    """Compare the repo's own instructions with what actually ran. Never overwrites: `write` only
    when the README documents nothing, `propose` otherwise.

    A README is a single repository's file — unlike start/stop/status, there is no "union" version
    of it. On a multi-repository solution this picks the first part, the same repository
    `_improve_root` would ordinarily have named too (root_dir mirrors the default part) — the same
    choice `_component_state` already makes for the same reason (see its docstring)."""
    import os
    import tempfile
    from glyph.devenv.readme import readme_action
    parts = await _devenv_parts(project_id)
    if not parts:
        return {"ok": False, "error": "no project directory"}
    root = parts[0][1]
    path = os.path.join(root, "README.md")
    current = ""
    if os.path.exists(path):
        # Strict, never `errors="replace"`: this file gets read and then written back whole, so a
        # lenient decode would permanently replace a byte we could not read with U+FFFD. A README we
        # cannot decode is one we refuse to rewrite — someone else's file, damaged silently, is not a
        # trade this feature is allowed to make.
        try:
            with open(path, encoding="utf-8") as f:
                current = f.read()
        except UnicodeDecodeError as exc:
            return {"ok": False, "action": "none",
                    "error": f"README.md is not valid UTF-8 ({exc.reason} at byte {exc.start}) — "
                             f"Glyph will not rewrite a file it cannot read exactly"}
    proj = await app.state.db.get_project(project_id)
    res = readme_action(current, body.get("services") or [], (proj or {}).get("name") or project_id)
    if res["action"] == "write":
        # Atomic: write a sibling temp file and rename it over the original, so a crash mid-write
        # leaves the old README intact instead of a truncated one. The temp file must share the
        # directory — `os.replace` is only atomic within a filesystem.
        body_text = (current.rstrip() + "\n\n" if current.strip() else "") + res["text"]
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".README.md.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(body_text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    return {"ok": True, **res}


@app.post("/api/projects/{project_id}/improve/scan")
async def improve_scan(project_id: str, body: ImproveScan):
    return await _improve_scan_core(project_id, body.categories)


#: What `product_check` may run (tools/product_check.py). Review, research and initiatives are not
#: here: a run reviews with files/code_search and files with propose_improvements, and ideas come
#: from the `ideas` rhythm and file_ideas.
PRODUCT_CHECK_KINDS = ("scan", "audit", "uxwalk", "design", "usertest")
#: The kinds that look at the running product, so need a surface (or the legacy preview URL).
_PRODUCT_CHECK_SURFACE = frozenset({"audit", "uxwalk", "design", "usertest"})
#: A user test drives an interactive session with a browser: the person's consent starts one.
USERTEST_UNATTENDED = "a user test is started when the person asks for one"


async def _product_check_runner(project_id: str, kind: str, *, quote: str = "", part: str = "",
                                area: str = "", surface: str = "", unattended: bool = False) -> dict:
    """Run one product check for a run — in the person's words, or on the rhythm (`survey`) — through
    the SAME core the Improve button calls. Measurements (scan, audit) are written as they always
    were; what a model judges (the design review, the UX walk) goes through the second check and the
    attention cap (`checked=True`). The result is the core's, without the board: counts, what was
    held and why, and why not when nothing ran."""
    if kind not in PRODUCT_CHECK_KINDS:
        return {"ok": False, "error": f"kind must be one of: {', '.join(PRODUCT_CHECK_KINDS)}"}
    if kind == "usertest" and unattended:
        return {"ok": False, "error": USERTEST_UNATTENDED}
    surface = (surface or "").strip()
    if kind in _PRODUCT_CHECK_SURFACE:
        # The same rule the autopilot's own look at the product uses (`_autopilot_surface`): the
        # first surface, else the preview URL — or the named one, when a name is given.
        found, why = await _surface_for(project_id, surface)
        if found is None:
            return {"ok": False, "error": f"no {kind} was run: {why}"}
    # `quote` reaches here only when the tool found it in the person's own messages (M5).
    said = " ".join((quote or "").split())[:160]
    _autopilot_log(project_id, f"🗣 {kind} — asked for" + (f" in these words: “{said}”" if said else ""))
    person_asked = not unattended
    if kind == "scan":
        res = await _improve_scan_core(project_id, sorted(_AUTOPILOT_VERIFIABLE),
                                       unattended=unattended)
    elif kind == "audit":
        res = await _improve_audit_core(project_id, surface)
    elif kind == "uxwalk":
        res = await _improve_uxwalk_core(project_id, surface, checked=True, person_asked=person_asked)
    elif kind == "design":
        label = _project_path(part, area) if part else (area or "")
        res = await _improve_design_review_core(project_id, label, [], surface, checked=True,
                                                person_asked=person_asked)
    else:
        res = await _improve_usertest_core(project_id, surface)
    return _product_check_result(kind, res)


def _product_check_result(kind: str, res: dict) -> dict:
    """The core's answer for a run: everything but the whole board, plus one sentence computed from
    it. A check that could not run says so; nothing here reads as clean that did not run."""
    out = {k: v for k, v in (res or {}).items() if k != "proposals"}
    out["kind"] = kind
    if not out.get("ok"):
        out.setdefault("error", "the check did not run")
        return out
    if kind == "scan":
        s = out.get("scanned") or {}
        summary = f"scanned: {s.get('shown', 0)} finding(s) on the list of {s.get('total', 0)} found"
        if out.get("auto_left_for_you"):
            summary += (f"; {out['auto_left_for_you']} set to fix automatically were not started — "
                        "nobody is watching this run; the digest offers them")
    elif kind == "usertest":
        summary = "a user-test session was started; its findings are filed when it ends"
    else:
        found = out.get("found", out.get("reviewed", 0))
        summary = f"{kind}: {found} finding(s)"
        if "written" in out:
            summary += f", {out['written']} listed"
        if out.get("held"):
            summary += f", {len(out['held'])} held by the second check ({out.get('checked_by', '')})"
    if out.get("not_filed"):
        # The check could not run: nothing was filed, and nothing was "held" by a check that did
        # not happen (final review M7).
        summary = f"{kind}: {out.get('found', out.get('reviewed', 0))} finding(s) — not filed: {out['not_filed']}"
    out["summary"] = summary
    return out


async def _improve_scan_core(project_id: str, categories, *, unattended: bool = False) -> dict:
    """The scanners over every repository, written as a measurement (`replace_for_categories`, never
    second-checked). Shared by the Scan button and `product_check(kind="scan")`.

    `unattended`: nobody is present (a survey at night). Then nothing is auto-dispatched — a fix run
    that stops to ask would hold its repository's lease all night — and the `auto` items stay on the
    list, where the morning digest offers them and the autopilot can take them."""
    from glyph.improve.scan import scan_project, scan_solution
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.sweeps import SweepStore
    cats = set(categories)
    markers = SweepStore(project_dir(project_id)).load()
    # Every repository of the solution, not the one the project root happens to name. Each finding
    # carries its part, which is what lets Fix, Merge and PR act in the right one.
    parts = [(str(p.get("name") or ""), str(p.get("root_dir") or ""))
             for p in await app.state.db.list_parts(project_id)]
    parts = [(n, r) for n, r in parts if r]
    if parts:
        changed = await _sweep_changed_files(markers, parts, cats)
        result = await scan_solution(parts, cats, _run_command, changed_files=changed)
    else:
        root = await _improve_root(project_id)
        if not root:
            return {"ok": False, "error": "no project directory"}
        changed = await _sweep_changed_files(markers, [("", root)], cats)
        result = await scan_project(root, cats, _run_command, changed_files=changed)
    store = ProposalStore(project_dir(project_id))
    full = store.replace_for_categories(cats, result.proposals)
    # auto tier: proposals in a category set to 'auto' fix themselves now (serialized via the queue,
    # capped per scan; the queue pause is the kill switch). Never auto-merges — leaves a branch.
    config = await app.state.db.get_improve_config(project_id)
    auto_dispatched = 0
    auto_left = 0
    for p in full:
        if not (p.status == "proposed" and config.get(p.category) == "auto"):
            continue
        if unattended:
            auto_left += 1                    # offered in the digest; never dispatched with nobody there
            continue
        if auto_dispatched >= _AUTO_CAP:
            break
        # Reached only with someone present (an unattended scan dispatched nothing above), so the
        # fix run is attended, as the button's always was.
        r = await dispatch_fix_run(app.state.db, app.state.engine, project_id, p.id, run_command=_run_command)
        if r.get("ok"):
            auto_dispatched += 1
    final = store.load() if auto_dispatched else full
    # Surface the truncation so a capped scan isn't silent (the flip side of the old "silently 0") —
    # dropped_swept is the same idea for a sweep marker: a suppression that isn't visible here is how
    # a real problem gets hidden.
    return {"ok": True, "auto_dispatched": auto_dispatched,
            **({"auto_left_for_you": auto_left} if auto_left else {}),
            "scanned": {"total": result.total, "shown": result.shown,
                        "dropped_severity": result.dropped_severity, "dropped_cap": result.dropped_cap,
                        "dropped_swept": result.dropped_swept},
            "proposals": [_board_row(p) for p in final if p.status != "dismissed"]}


@app.post("/api/projects/{project_id}/improve/sweep")
async def improve_sweep(project_id: str, body: SweepMark):
    """The human action: "I have dealt with this pile." Records ONE repository's CURRENT commit as
    the sweep marker for one stock category (bugfix/security — see glyph.improve.sweeps), in that
    repository alone. Every finding already in a file at this commit, IN THAT REPOSITORY, is the
    pile being declared dealt with; a file touched again after this keeps reporting normally, and so
    does every other repository of the project — a marker's commit only ever means something in the
    one repository it came from.

    A single-repository project has no parts, so `body.part` is ignored and the marker is recorded
    as part == "" — the same key a marker written before parts existed is read back as. A project
    WITH parts requires a real part name; there is no meaningful "sweep everything" default because
    each repository's HEAD is a different commit.

    Deliberately the ONLY call site that writes a marker — never automatic, and in particular never
    triggered by a scan category coming back empty (a scanner that failed to run also returns
    nothing; see scan.py's ScanRun.failed and the module docstring of sweeps.py)."""
    from glyph.improve.sweeps import SweepStore, STOCK_CATEGORIES
    if body.category not in STOCK_CATEGORIES:
        return {"ok": False, "error": f"sweep markers are only for {sorted(STOCK_CATEGORIES)}, "
                                       f"not {body.category!r}"}
    parts = [(str(p.get("name") or ""), str(p.get("root_dir") or ""))
             for p in await app.state.db.list_parts(project_id)]
    parts = [(n, r) for n, r in parts if r]
    if parts:
        part = body.part or ""
        root = next((r for n, r in parts if n == part), None)
        if not root:
            names = sorted(n for n, _ in parts)
            error = (f"no such part {part!r} — this project has {names}" if part
                    else f"this project has several repositories ({names}) — name one to sweep")
            return {"ok": False, "error": error}
    else:
        part = ""                    # the single-repository case — body.part is ignored
        root = await _improve_root(project_id)
        if not root:
            return {"ok": False, "error": "no project directory"}
    commit = (await _run_command(["git", "rev-parse", "HEAD"], root)).strip()
    if not commit:
        return {"ok": False, "error": "could not resolve the current commit — is this a git repository?"}
    SweepStore(project_dir(project_id)).set_marker(body.category, commit, part=part)
    return {"ok": True, "category": body.category, "part": part, "commit": commit}


@app.get("/api/projects/{project_id}/improve/sweep")
async def improve_sweep_markers(project_id: str):
    """The other half of the human action: whether a category is currently swept at all. Without
    this, a marker is invisible the moment it does its job — the Sweep button only renders for a
    category that still has items, so a fully-swept category has nowhere left on the board to show
    it was ever touched, and the only way to find out is reading sweeps.json by hand."""
    from glyph.improve.sweeps import SweepStore
    markers = SweepStore(project_dir(project_id)).load()
    return {"markers": [{"category": cat, "part": part, "commit": m.commit, "swept_at": m.swept_at}
                        for (part, cat), m in sorted(markers.items())]}


@app.delete("/api/projects/{project_id}/improve/sweep/{category}")
async def improve_unsweep(project_id: str, category: str, part: str = ""):
    """Undo a sweep: every finding in `category` (in `part`) reports normally again on the next
    scan, the same as before it was ever swept. `part` defaults to "" — the single-repository case,
    the same default `improve_sweep` uses."""
    from glyph.improve.sweeps import SweepStore, STOCK_CATEGORIES
    if category not in STOCK_CATEGORIES:
        return {"ok": False, "error": f"sweep markers are only for {sorted(STOCK_CATEGORIES)}, "
                                       f"not {category!r}"}
    SweepStore(project_dir(project_id)).clear_marker(category, part=part)
    return {"ok": True, "category": category, "part": part}


@app.post("/api/projects/{project_id}/improve/reset")
async def improve_reset(project_id: str):
    """Start the board over: remove every proposal and every sweep marker.

    Not a new kind of deletion — `sweeps.py` already names this as the way to start over ("deleting
    that directory to start over un-sweeps everything along with everything else it resets"), and
    this makes it pressable. The two belong together: a marker suppresses a whole pile, and leaving
    markers behind would hand the user an empty board that never refills.

    It takes the `improve/` directory and nothing else, which is the whole difference from
    `reset_project` above: that one clears the project data directory entry by entry (everything but
    `docs/`, see `persistence/reset.py::_clear_project_dir`) and is the right tool when Glyph should
    forget the project. This one is for a board carrying findings you no longer want to build on,
    and it leaves the knowledge about the code standing — the integration scan, orientation — along
    with `outcomes.json`, which records what this user tends to accept and is about them rather than
    about these rows.

    The counts are what it REMOVED, reported so the UI can say what happened rather than guess. A
    board whose JSON cannot be parsed counts 0 and is still removed: that is precisely the state a
    person resets from, and refusing there would trap them.
    """
    from glyph.improve.sweeps import SweepStore
    from glyph.knowledge.improve import ProposalStore
    pdir = project_dir(project_id)
    n_proposals = len(ProposalStore(pdir).load())
    n_markers = len(SweepStore(pdir).load())
    board = os.path.join(pdir, "improve")
    try:
        shutil.rmtree(board)
    except FileNotFoundError:
        pass                      # never scanned, or already reset — the end state is what was asked
    except OSError as e:
        return {"ok": False, "error": f"could not remove {board}: {e}"}
    return {"ok": True, "proposals": n_proposals, "sweep_markers": n_markers}


def _board_row(p) -> dict:
    """A proposal as the Improve board receives it: the ledger's fields plus `path` — "fix" or
    "plan", which one control the card offers. Derived here on every read, never stored, so it can
    never disagree with the rule that decides it (`improve.dispatch.path_for`). `serves` is what the
    item serves (improve/serves.py) — stored, or derived for an item stored without it."""
    from glyph.improve.dispatch import path_for
    from glyph.improve.serves import serves_of
    return {**p.to_dict(), "path": path_for(p), "serves": serves_of(p).to_dict()}


@app.get("/api/projects/{project_id}/digest")
async def get_digest(project_id: str):
    """The digest since the person last opened the Improve tab ("since you last looked"), or of the
    last 24 hours for a first look. Derived from them opening it — nothing to maintain."""
    from datetime import datetime, timezone
    from glyph.improve.digest import DigestState, digest_for, window_start
    pdir = project_dir(project_id)
    now = datetime.now(timezone.utc)
    state = DigestState(pdir).load()
    since = window_start(str(state.get("last_seen_at") or ""), now)
    return digest_for(pdir, since=since, until=now.isoformat(timespec="seconds"),
                      seen=state.get("seen") or {}).to_dict()


class DigestSeen(BaseModel):
    #: The end time of the digest the person was shown — what was seen is what that digest held,
    #: not everything up to the moment this request arrives.
    until: str = ""
    #: The items it showed: each is recorded as seen, so a waiting item reads as new until then.
    ids: list[str] = []


@app.post("/api/projects/{project_id}/digest/seen")
async def digest_seen(project_id: str, body: DigestSeen | None = None):
    """The person was shown the digest: the tab's window starts again from ITS end time, and each
    item it showed is recorded as seen then. The morning notification's own window
    (`last_digest_at`) is not touched."""
    from datetime import datetime, timezone
    from glyph.improve.digest import DigestState, _parse, mark_seen
    body = body or DigestSeen()
    now = datetime.now(timezone.utc)
    shown = _parse(body.until)
    at = (min(shown, now) if shown is not None else now).isoformat(timespec="seconds")
    state = DigestState(project_dir(project_id))
    state.update(last_seen_at=at, seen=mark_seen(state.load(), list(body.ids or []), at))
    return {"ok": True, "last_seen_at": at}


@app.get("/api/projects/{project_id}/improve/proposals")
async def get_improve(project_id: str):
    from glyph.knowledge.improve import ProposalStore
    proposals = ProposalStore(project_dir(project_id)).load()
    config = await app.state.db.get_improve_config(project_id)
    repo = await _github_repo_for_project(project_id)
    autopilot = await app.state.db.get_autopilot(project_id)
    return {"proposals": [_board_row(p) for p in proposals], "config": config,
            "github": bool(repo), "autopilot": autopilot,
            "autopilot_log": _autopilot_logs.get(project_id, [])}


async def _github_repo_for_project(project_id: str, root: str = "") -> dict | None:
    """The github_repos row linked to this project (for PR delivery), or None for a plain folder.

    `root` names the directory the answer must be about. This returned the FIRST row matching the
    project id, which was right while a project meant one repository — adopting the parts of a
    multi-repo solution attaches one row per part to the SAME project, and the answer became
    whichever the database happened to list first.

    `open_proposal_pr` uses this to check that the tree it is about to push from is that repo's
    clone. Handed an arbitrary one of four, the check compares against the wrong repository: it
    either refuses a correct push or lets one through from a tree that does not hold the branch.

    A directory identifies its repository exactly, so match by containment — a fix runs somewhere
    INSIDE the tree, not at its root — and take the longest match so a repo nested in another
    resolves to the inner one. With no `root`, the old first-match answer stands, which is what a
    single-repository project has always got."""
    rows = [r for r in await app.state.db.list_github_repos()
            if r.get("project_id") == project_id]
    if not root:
        return rows[0] if rows else None
    here = os.path.realpath(root)
    best, best_len = None, -1
    for r in rows:
        lp = str(r.get("local_path") or "")
        if not lp:
            continue
        try:
            base = os.path.realpath(lp)
            if os.path.commonpath([here, base]) != base:
                continue
        except (OSError, ValueError):       # unresolvable path, or different drives on Windows
            continue
        if len(base) > best_len:
            best, best_len = r, len(base)
    return best


# ---- improve autopilot -----------------------------------------------------
# The autonomous loop (see improve/autopilot.py). One background task per project; all the loop's
# side-effects (dispatch, gate wait, branch delivery, refill, state) are built here as real deps.

_autopilot_tasks: dict[str, "asyncio.Task"] = {}
# A rolling activity feed per project so the user can see EXACTLY what the autopilot is doing — the loop
# narrates every step here (incl. the refill LLM work that runs outside a session), and each line can
# carry the fix session_id so the UI offers a "watch" link. Kept in memory + mirrored into get_improve.
_autopilot_logs: dict[str, list[dict]] = {}
_AUTOPILOT_LOG_CAP = 80
#: How the loop waits for a fix to end: a poll every AUTOPILOT_POLL_S, giving up after
#: AUTOPILOT_WAIT_POLLS of them (~2 h) — polls during a video render excluded.
AUTOPILOT_POLL_S = 2
AUTOPILOT_WAIT_POLLS = 3600
#: 'build' = the project's own build/typecheck/lint failing. First in every sense: a repo that does not
#: compile makes every other gate meaningless, so it is scanned and fixed ahead of the rest.
_AUTOPILOT_VERIFIABLE = {"build", "bugfix", "security", "dependencies", "performance"}


def _autopilot_log(project_id: str, text: str, *, session_id: str | None = None, kind: str = "info") -> None:
    line = {"t": time.time(), "text": text, "session_id": session_id, "kind": kind}
    buf = _autopilot_logs.setdefault(project_id, [])
    buf.append(line)
    del buf[:-_AUTOPILOT_LOG_CAP]                       # keep only the most recent lines
    try:
        hub.broadcast({"type": "autopilot_log", "project_id": project_id, "line": line})
    except Exception:
        pass
#: 'health' = self-run product-audit findings (broken links / SEO / a11y / weight). Subjective (human
#: reviews the fix; scope is advisory since a health fix touches code, not the audited route).
#: 'issue' = work adopted FROM the GitHub issue queue (a human asked for it). Subjective: an issue has
#: no deterministic finding-gone oracle, so scope is advisory and the human judges "fixed".
_AUTOPILOT_SUBJECTIVE = {"ui", "ux", "design", "improvement", "health", "issue"}
#: Goal-gap initiatives autopilot BUILDS on their own branch for human accept/reject (not gate-merged).
_AUTOPILOT_INITIATIVE = {"initiative"}
_AUTOPILOT_ALL = _AUTOPILOT_VERIFIABLE | _AUTOPILOT_SUBJECTIVE | _AUTOPILOT_INITIATIVE
#: How many built-but-unreviewed initiatives autopilot may queue before it stops building new ones.
INITIATIVE_REVIEW_CAP = 2

# Auto-detected review areas: a repository's top-level source folders. Subjective proposals are
# scoped to one of these (never area='') so they pass the gate and CAN be auto-fixed.
_SRC_SKIP = {"node_modules", "dist", "build", "out", "coverage", "public", "vendor", "target",
             ".next", ".turbo", ".cache", "venv", ".venv", "__pycache__", "docs", ".git"}
_CODE_EXT = {".py", ".ts", ".tsx", ".js", ".jsx", ".vue", ".svelte", ".go", ".rs", ".java",
             ".rb", ".php", ".css", ".scss", ".astro"}


def _dir_has_code(path: str, max_depth: int = 2) -> bool:
    for dirpath, dirnames, filenames in os.walk(path):
        dirnames[:] = [d for d in dirnames if d not in _SRC_SKIP and not d.startswith(".")]
        if any(os.path.splitext(f)[1] in _CODE_EXT for f in filenames):
            return True
        if dirpath[len(path):].count(os.sep) >= max_depth:
            dirnames[:] = []
    return False


def _detect_source_areas(root: str, cap: int = 6) -> list[str]:
    """Top-level folders that contain code (skipping build/vendor junk) — used to scope subjective
    autopilot proposals."""
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    areas = [n for n in names if not n.startswith(".") and n not in _SRC_SKIP
             and os.path.isdir(os.path.join(root, n)) and _dir_has_code(os.path.join(root, n))]
    return areas[:cap]


_UI_EXT = {".tsx", ".jsx", ".vue", ".svelte", ".astro"}


def _detect_ui_area(root: str) -> str:
    """The top-level source folder with the most UI/frontend files — where a visual design fix belongs
    (a whole-app screenshot review scoped to the WRONG folder can never land). '' when none is
    identifiable, in which case the design review is skipped rather than mis-scoped."""
    best, best_n = "", 0
    for area in _detect_source_areas(root):
        n = 0
        for _dp, dns, fns in os.walk(os.path.join(root, area)):
            dns[:] = [d for d in dns if d not in _SRC_SKIP and not d.startswith(".")]
            n += sum(1 for f in fns if os.path.splitext(f)[1] in _UI_EXT)
        if n > best_n:
            best, best_n = area, n
    return best


async def _default_branch(root: str) -> str:
    """The repository's default branch.

    `rev-parse --abbrev-ref origin/HEAD` prints the literal `origin/HEAD` when that ref does not
    exist — and it usually does not: it is written by `clone` or an explicit `remote set-head`, so a
    repo created locally and pushed has none. Splitting that on "/" yields the string "HEAD", which
    is not a branch: it made the shift refuse to start with "switch back to 'HEAD' first", and made
    the leftover-recovery try `git checkout HEAD` (a no-op on a symbolic HEAD) and then report the
    checkout stuck. Observed on the user's own `acme.example`. `symbolic-ref` is the form that
    fails cleanly, and is what `improve/dispatch._default_branch` already uses."""
    ref = (await _run_command(
        ["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], root)).strip()
    if ref and "/" in ref and not ref.endswith("/HEAD"):
        return ref.split("/", 1)[1]
    for b in ("main", "master"):
        if (await _run_command(["git", "rev-parse", "--verify", "--quiet", b], root)).strip():
            return b
    return "main"


async def _autopilot_recover_tree(root: str, work_branch: str = "") -> dict:
    """Make the tree clean AND on the branch a shift starts from before starting.

    That branch is the project's WORKING LINE when it has nominated one, and the repository's
    default branch otherwise. Written when those were the same thing, this refused to start a shift
    the moment a line was in use: `ensure_on_work_branch` puts the checkout on the line to cut a fix
    from it, the run restores it there, and the next shift then found `beta` and said "the checkout
    is on 'beta', not 'main' — every fix would be based on it". The reasoning was right and the
    branch it named was wrong.

    A shift must begin where the project's work begins. `dispatch_fix_run` bases a fix on the
    `improve/autopilot` tip if it exists and otherwise on HEAD, so whatever branch the checkout was
    left on becomes the base of every fix in that repository — and in ship mode, of every PR opened
    from it. Found live: one part of a four-repo solution was sitting, clean, on a fix branch from
    the day before, and a clean tree used to be the end of the question.

    Three cases. Dirty on an autopilot branch (improve/* or fix/*) — the autopilot's OWN leftover,
    e.g. a server killed mid-run — is committed there and left behind. Anything on the user's own
    branch, dirty or clean, is refused rather than touched. Otherwise: return to the default."""
    try:
        # `-uall`, matching `describe_uncommitted` — the source-control bar and this guard must
        # answer the same question about the same tree. Nothing is exempt: a leftover `docs/atlas/`
        # is the person's own file, and reading past it here made an atlas-only dirty tree look
        # clean, so `git checkout start` below carried their edit onto another branch instead of
        # leaving it where they could commit it (the bar, which no longer hides it, would have
        # offered exactly that).
        clean = not (await _run_command(
            ["git", "status", "--porcelain", "-uall"], root)).strip()
        cur = (await _run_command(["git", "rev-parse", "--abbrev-ref", "HEAD"], root)).strip()
        # `default` stays the repository's own default — it is the fallback AND what a missing line
        # means. `start` is where this project's work actually begins.
        default = await _default_branch(root)
        start = work_branch or default
        if clean:
            # No branch readable at all (not a git repo, or an empty one) is not evidence of being
            # on the wrong one. Nothing was observed, so nothing is claimed — start as before.
            if not cur or cur == start:
                return {"ok": True}                      # already where a shift should start
            # A detached HEAD is nobody's working branch and a clean tree loses nothing by leaving
            # it, so it is restored like an autopilot leftover rather than refused. The repository's
            # DEFAULT branch is the same case once a line is nominated: nothing checks the line out
            # when it is chosen — `create_work_branch` only makes the ref — so every repository sits
            # clean on `main`, and refusing that refused the first shift after nominating a line, in
            # every repository at once, before any of them was looked at.
            if not (cur == "HEAD" or cur == default
                    or cur.startswith("improve/") or cur.startswith("fix/")):
                return {"ok": False, "error": (
                    f"the checkout is on '{cur}', not '{start}' — every fix would be based on it. "
                    f"Switch back to '{start}' first")}
            await _run_command(["git", "checkout", start], root)
            landed = (await _run_command(["git", "rev-parse", "--abbrev-ref", "HEAD"], root)).strip()
            if landed != start:
                return {"ok": False, "error": f"could not restore '{start}' (stuck on '{landed}')"}
            return {"ok": True, "recovered_from": cur}
        if not (cur.startswith("improve/") or cur.startswith("fix/")):
            return {"ok": False, "error": f"you have uncommitted changes on '{cur}' — commit or stash them first"}
        await _run_command(["git", "add", "-A"], root)
        await _run_command(["git", "-c", "user.name=glyph-autopilot", "-c", "user.email=autopilot@glyph.local",
                            "commit", "--no-verify", "-m",
                            _coauthor.with_trailer("autopilot: recover leftover changes")], root)
        await _run_command(["git", "checkout", start], root)
        landed = (await _run_command(["git", "rev-parse", "--abbrev-ref", "HEAD"], root)).strip()
        if landed != start:
            return {"ok": False, "error": f"could not restore '{start}' (stuck on '{landed}')"}
        return {"ok": True, "recovered_from": cur}
    except Exception as e:
        return {"ok": False, "error": f"tree recovery failed: {e}"}


async def _autopilot_surface(project_id: str) -> tuple["Surface | None", list]:
    """The surface an AUTONOMOUS capability works against, plus the project's accounts.

    Resolved through `_surface_for`, never off `preview_url` directly. The UI tells the operator that
    surfaces SUPERSEDE the Preview URL field (see ProjectPanel and SurfacesSettings), so an operator
    who configures surfaces and empties `preview_url` must not silently lose the autonomous half of
    these capabilities — and a project with BOTH configured must not audit one URL behind the button
    and a different one during the shift. `_surface_for("")` keeps the `preview_url` fallback, so a
    project that never configured a surface behaves exactly as it always has. `None` means neither
    exists, which is the caller's "nothing to look at — skip" case."""
    from glyph.knowledge.surfaces import parse
    proj = await app.state.db.get_project(project_id) or {}
    surface, _err = await _surface_for(project_id, "")
    _, accounts = parse(proj.get("surfaces") or "")
    return surface, accounts


async def _product_evidence(project_id: str, surface, accounts: list) -> tuple[list[dict], str, bool]:
    """Screenshots + visible text of the running product, for the goal-gap finder.

    This evidence is OPTIONAL — the finder still runs on the goal alone, which is exactly what a
    project with no surface at all gets. So a refused sign-in DEGRADES here (loudly) instead of
    refusing the scan, unlike audit/uxwalk/design-review where the findings gathered would REPLACE
    the real ones. What it must never do is quietly feed the login page in as if it were the product.

    Returns `(shots, page_text, sign_in_refused)`. The third value tells the caller whether an empty
    result already came with an honest, SPECIFIC explanation (logged right here) — so it knows not to
    follow up with its own generic "couldn't load the preview URL" line, which is a dev-server
    diagnosis and wrong for what was actually a credential problem."""
    if surface is None or not surface.url:
        return [], "", False
    try:
        return (await _capture_design(surface.url, accounts=accounts, account=surface.account),
                await _capture_page_text(surface.url, accounts=accounts, account=surface.account), False)
    except SignInRefused as e:
        _autopilot_log(project_id, f"   → could not sign in to {surface.name}: {e.reason} "
                       "— analysing the goal without a live look", kind="error")
        return [], "", True


async def _second_check(project_id: str, proposals: list, *, person_asked: bool = False):
    """A model's findings from a server-side path, through the second check (Task 1 of phase 6):
    `(listable, held, result)`. The check fails closed — no engine to run it, or an engine that
    raised, is a check that could not run, and nothing is listed. `person_asked`: the person asked
    for this check in words, so a refuted or unconfirmed finding is listed with its verdict."""
    from glyph.agent.second_opinion import CheckResult
    from glyph.improve.finding_check import apply_verdicts
    checker = getattr(getattr(app.state, "engine", None), "check_findings", None)
    if checker is None:
        result = CheckResult({}, "", failed="no second check is available in this context")
    else:
        try:
            result = await checker(project_id, proposals)
        except Exception as e:                              # noqa: BLE001 — fail closed, say why
            result = CheckResult({}, "", failed=str(e) or type(e).__name__)
    listable, held = apply_verdicts(proposals, result, person_asked=person_asked)
    return listable, held, result


async def _write_model_findings(project_id: str, proposals: list, *, checked: bool,
                                person_asked: bool, direct, clear, novel=None) -> tuple[list, dict]:
    """Write a model's findings. Unchecked (`direct()`, the old `replace_*` call) is the button's
    own path, unchanged until the buttons go; checked is how a run reaches the same code
    (product_check, the survey rhythm): the second check, then the attention cap, every verdict
    logged. Returns (the ledger, what the result adds: written / held / who checked / not filed)."""
    from glyph.knowledge.improve import ProposalStore
    if not checked:
        return direct(), {}
    if not proposals:
        # Nothing found: the pile is replaced by nothing, as the button's path always did.
        return clear(ProposalStore(project_dir(project_id))), {"written": 0, "held": []}
    listable, held, result = await _second_check(project_id, proposals, person_asked=person_asked)
    written, _n = _list_checked(project_id, proposals, listable, result, clear=clear, novel=novel)
    info: dict = {"written": written,
                  "held": [{k: h[k] for k in ("title", "verdict", "why")} for h in held],
                  "checked_by": result.label}
    if result.failed:
        info["not_filed"] = f"the second check could not run: {result.failed}"
    return ProposalStore(project_dir(project_id)).load(), info


def _list_checked(project_id: str, proposals: list, listable: list, result, clear,
                  novel=None) -> tuple[int, int]:
    """`finding_check.list_checked` for a project: returns (written, held by the check)."""
    from glyph.improve.finding_check import list_checked
    written, _dropped = list_checked(project_dir(project_id), proposals, listable, result,
                                     clear=clear, novel=novel)
    return written, (len(proposals) if result.failed else len(proposals) - len(listable))


def _checked_line(what: str, written: int, held: int, result) -> str:
    """The feed's line for one refill: the real counts, and a check that could not run said so."""
    if result.failed:
        return f"   → the second check could not run ({result.failed}) — {what} left as it was"
    line = f"   → {written} suggestion(s) for {what}"
    if held:
        line += f"; {held} held by the second check ({result.label})"
    return line


async def _autopilot_initiative_refill(project_id: str, root: str) -> None:
    """Autonomously find goal-gap initiatives (once per session) so autopilot can build them. Needs a
    Goal set; screenshots + page text are best-effort. Mirrors the on-demand Find-initiatives endpoint."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.initiatives import make_initiative_finder
    proj = await app.state.db.get_project(project_id)
    # The Steward's charter is the richer mandate — prefer it over the one-line goal when it exists, so
    # initiative-finding is steered by the full positioning/audience/metric picture.
    charter = ((await app.state.db.get_steward(project_id)).get("charter") or "").strip()
    goal = charter or ((proj or {}).get("goal") or "").strip()
    if not goal:
        _autopilot_log(project_id, "   → initiatives enabled but no Goal/charter set — skipping", kind="error")
        return
    _autopilot_log(project_id, "🎯 Looking for goal-gap initiatives…")
    surface, accounts = await _autopilot_surface(project_id)
    shots, page_text, _sign_in_refused = await _product_evidence(project_id, surface, accounts)
    try:
        from glyph.knowledge.improve import novel_initiatives
        proposals = await make_initiative_finder(build_llm())(goal, shots, page_text)
        listable, _held, result = await _second_check(project_id, proposals)
        written, held = _list_checked(
            project_id, proposals, listable, result,
            clear=lambda store: store.replace_initiatives([]),
            novel=novel_initiatives)
        _autopilot_log(project_id, _checked_line("the goal", written, held, result),
                       kind="error" if result.failed else "success")
    except Exception as e:
        _autopilot_log(project_id, f"   → initiative scan failed: {e}", kind="error")


def _record_outcome(project_id: str, proposal_id: str, accepted: bool) -> None:
    """Tally a human decision (merge/PR/accept = accepted; dismiss/reject = rejected) so the value score
    learns what this project's owner keeps or throws away. Best-effort."""
    try:
        from glyph.knowledge.improve import ProposalStore
        from glyph.steward.outcomes import OutcomeStore
        p = next((x for x in ProposalStore(project_dir(project_id)).load() if x.id == proposal_id), None)
        if p:
            OutcomeStore(project_dir(project_id)).record(p.category, accepted)
    except Exception:
        pass


async def _post_shift_report(project_id: str, store_dir: str, autopilot: dict) -> None:
    """The Steward's standup at the end of a shift: summarised to the feed. It no longer pushes a
    notification — a night's shifts are told once, in the morning digest (improve/digest.py,
    `Scheduler.maybe_digest`): a digest of the night, not a stream."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.steward.report import summarize_shift
    proposals = [p.to_dict() for p in ProposalStore(store_dir).load()]
    rep = summarize_shift(proposals, autopilot)
    _autopilot_log(project_id, f"📋 {rep['summary']}", kind="success")
    for item in rep["needs_you"]:
        _autopilot_log(project_id, f"   • {item}")


async def _autopilot_audit_refill(project_id: str) -> None:
    """Autonomously audit the running site (once per shift) so the loop works from product evidence.
    Needs a surface (or the legacy preview URL); deterministic (no LLM); best-effort. Mirrors the
    on-demand audit endpoint — including which URL it picks, which is the whole point of resolving it
    through `_autopilot_surface` rather than reading `preview_url` here."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.audit import run_audit
    surface, accounts = await _autopilot_surface(project_id)
    if surface is None:
        _autopilot_log(project_id, "   → health audit enabled but no surface (or preview URL) set "
                       "— skipping", kind="error")
        return

    async def _fetch_dom(u: str) -> dict:
        return await _audit_fetch_dom(u, accounts=accounts, account=surface.account)

    check_link = None if surface.account else _audit_check_link      # see `improve_audit`
    _autopilot_log(project_id, "🔎 Auditing the running site "
                   f"({_audit_check_names(check_link)})…")
    if check_link is None:
        _autopilot_log(project_id, "   → signed-in surface: skipping the link check "
                       "(the link checker has no session, so every link would read as broken)")
    try:
        props, any_loaded = await run_audit(surface.url, fetch_dom=_fetch_dom, check_link=check_link)
        if not any_loaded:
            # the site could not be reached — NOT the same as a clean audit that found nothing; leave
            # the existing findings alone rather than `replace_health([])`-ing them away.
            _autopilot_log(project_id, "   → could not load the preview URL — leaving the previous "
                           "findings alone", kind="error")
            return
        _part = await _preview_part_name(project_id, declared=surface.part)
        for prop in props:
            prop.part = _part
        ProposalStore(project_dir(project_id)).replace_health(props)
        _autopilot_log(project_id, _improve_result_line(props) if props else "   → clean audit", kind="success")
    except SignInRefused as e:
        # `replace_health` REPLACES — auditing the login page would throw the real findings away.
        _autopilot_log(project_id, f"   → could not sign in to {surface.name}: {e.reason} "
                       "— leaving the previous findings alone", kind="error")
    except Exception as e:
        _autopilot_log(project_id, f"   → audit failed: {e}", kind="error")


# ---- the gauntlet loop -----------------------------------------------------
# Built work is judged against a CONCRETE reference by a fresh critic that never sees the builder's
# reasoning, and the largest gap is fed back for another round. The boundaries live in code (see
# improve/gauntlet.next_round), never in the prompt — and `enabled` is re-read at the START of every
# round, so switching the gauntlet off stops the loop after the current round without pausing the shift.

def _initiative_shot_b64(proposal_id: str, label: str) -> str:
    from glyph.persistence import initiative_shots
    return initiative_shots.read_shot_b64(proposal_id, label)


def _reference_shots(project_id: str) -> list[dict]:
    """The quality bar as images. Stored per project under the reserved id `__reference__` in the same
    place initiative before/after shots live."""
    from glyph.persistence import initiative_shots
    out = []
    for label in initiative_shots.list_shots(f"__reference__{project_id}"):
        b64 = initiative_shots.read_shot_b64(f"__reference__{project_id}", label)
        if b64:
            out.append({"label": label, "data_url": f"data:image/png;base64,{b64}"})
    return out


async def _gauntlet_round(project_id: str, pid: str, our_shots: list[dict]) -> dict:
    """Judge one built initiative against the reference and decide what happens next.

    Returns {'action': 'accept'|'continue'|'stop', 'reason'}. 'accept'/'stop' both mean the human now
    reviews it; only 'continue' re-opens the work for another builder round."""
    import random
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.gauntlet import (build_comparison, read_verdict, next_round, round_directive,
                                        project_reference_shots, _CRITIC_SYSTEM)
    store = ProposalStore(project_dir(project_id))

    def _bail(reason: str) -> dict:
        """Any exit that is NOT another round must drop `gauntlet_gap` — a stale gap left on the
        proposal would silently replace the next build's directive with an old critique."""
        props = store.load()
        for x in props:
            if x.id == pid and (x.source or {}).get("gauntlet_gap"):
                x.source = {k: v for k, v in (x.source or {}).items() if k != "gauntlet_gap"}
                store.save(props)
                break
        return {"action": "accept", "reason": reason}

    cfg = await app.state.db.get_gauntlet(project_id)          # re-read every round = the off switch
    if not cfg.get("enabled"):
        return _bail("")

    cur = next((x for x in store.load() if x.id == pid), None)
    if cur is None:
        return {"action": "accept", "reason": ""}

    # A CAPTURED reference WINS: capturing one is the person's deliberate act, and nothing derived
    # from a plan may displace it. The task tree's own reference file is what a project with no
    # capture uses instead — the spec's wording is "instead of *requiring* a separately captured
    # one", not "instead of the captured one".
    #
    # `root` is resolved here (rather than only below, for the artifact check) so it can bound the
    # search: this project's own blueprint stores only (`resolve_blueprint_base`'s two candidates),
    # never a wider walk of the disk. A proposal that names no part on a multi-repo project gets no
    # `root` and simply finds nothing, same as a project with no plan at all.
    root, _ = await _root_for_proposal(project_id, cur)
    captured = _reference_shots(project_id)
    if captured:
        reference = captured
    else:
        bases = ([os.path.join(root, ".glyph"), project_dir(project_id)] if root
                 else [project_dir(project_id)])
        reference = project_reference_shots(bases, root or "")
    if not reference or not our_shots:
        _autopilot_log(project_id, "   → gauntlet: no reference to compare against — skipping")
        return _bail("no reference set")

    state = (cur.source or {}).get("gauntlet") or {}
    rounds, max_rounds = int(state.get("rounds", 0) or 0), max(1, int(cfg.get("max_rounds") or 3))
    # Name the reference that is ACTUALLY being shown to the critic. Logging the captured
    # `reference_value` unconditionally told the person their own capture had been judged even on
    # the rounds where it had been replaced by a file off the plan.
    bar = ((cfg.get("reference_value") or "the captured reference") if captured
           else f"the plan's own reference {reference[0].get('path') or reference[0].get('label')}")
    _autopilot_log(project_id, f"🥊 Gauntlet round {rounds + 1}/{max_rounds} — comparing against {bar} "
                               f"(blind)…")

    ours_first = random.random() < 0.5        # blind: the critic can't learn that ours is always first
    content, ours_label = build_comparison(our_shots, reference, ours_first=ours_first)
    try:
        turn = await build_llm().complete(
            [{"role": "system", "content": _CRITIC_SYSTEM}, {"role": "user", "content": content}], [], None)
        verdict = read_verdict(turn.content, ours_label)
    except Exception as e:
        _autopilot_log(project_id, f"   → gauntlet: could not judge ({e}) — handing it to you", kind="error")
        return _bail("the comparison failed")

    # The artifact's identity is the BRANCH TIP, not a diff summary: `git diff --stat` is display text
    # for the cumulative diff against an unmoving base, so a round that rewrites lines it already
    # touched prints the identical string — and the stall guard would call real work "changed nothing".
    artifact = ""
    branch = (cur.source or {}).get("initiative_branch") or ""
    # The branch lives in whichever part this initiative was BUILT in, not the project's default
    # root — `_improve_root` mirrors the default part, so on a multi-repo project it would `git
    # rev-parse` a branch name that exists (if at all) in the wrong checkout. `root` was already
    # resolved via `_root_for_proposal` above (to bound the reference search); a proposal that names
    # no part on a multi-repo project just skips the artifact-identity check below rather than
    # guessing — the gauntlet still judges the shots, only the stall guard loses its signal.
    if branch and root:
        try:
            artifact = (await _run_command(["git", "rev-parse", branch], root)).strip()
        except Exception:
            artifact = ""
    decision = next_round(state, verdict, max_rounds=max_rounds, artifact_id=artifact)
    props = store.load()                      # persist the loop's state on the proposal itself
    for x in props:
        if x.id == pid:
            src = {**(x.source or {}), "gauntlet": decision["state"]}
            if decision["action"] == "continue":
                src["gauntlet_gap"] = round_directive(verdict["gap"], verdict.get("notes", ""),
                                                      decision["state"]["rounds"] + 1, max_rounds)
            else:
                src.pop("gauntlet_gap", None)
            x.source = src
    store.save(props)

    icon = {"accept": "🏅", "continue": "🔁", "stop": "🛑"}[decision["action"]]
    _autopilot_log(project_id, f"   {icon} gauntlet: {decision['reason']}",
                   kind="success" if decision["action"] == "accept" else "info")
    if verdict.get("notes"):
        _autopilot_log(project_id, f"   → critic: {verdict['notes']}")
    return decision


# ---- the issue-first work queue --------------------------------------------
# The GitHub issue list IS the work queue: every item the autopilot works on is filed as a bot-authored
# issue BEFORE execution and carries a visible lease label while in flight (outward), and a human-filed
# issue is adopted as a Proposal so it runs the same prioritisation + gate (inward). Every write is
# best-effort — GitHub being unreachable must never stall the loop — and gated on the repo's autonomy
# level, so a `manual` repo is never written to autonomously.

async def _issue_queue_repo(project_id: str, root: str = "") -> dict | None:
    """The repo whose issue list acts as this project's work queue, or None (plain folder, or a `manual`
    repo the loop must not write to on its own).

    `root` names the repository the answer must be about. Without it this returns whichever row the
    database lists first — right while a project meant one repository, wrong the moment a solution's
    four parts are each adopted as their own: every issue would then be filed on one of them while
    describing work in another, and the lease taken there too."""
    repo = await _github_repo_for_project(project_id, root)
    if not repo or (repo.get("autonomy_level") or "propose") not in ("propose", "auto"):
        return None
    return repo


async def _issue_queue_repos(project_id: str) -> list[tuple[str, dict]]:
    """(part_name, repo) for EVERY part of this project whose tracker Glyph may write to.

    The single-repo `_issue_queue_repo` answers about one of them, which is right for one proposal
    and wrong for a sweep: on a four-part solution the other three trackers were never listed, so an
    issue a person filed there was never adopted and a lease a crash left there was never released."""
    seen: set = set()
    out: list[tuple[str, dict]] = []
    for part in await _project_repo_parts(project_id):
        repo = await _issue_queue_repo(project_id, part.root_dir)
        if repo and repo["slug"] not in seen:
            seen.add(repo["slug"])
            out.append((part.name, repo))
    return out


async def _issue_repo_for_proposal(project_id: str, pid: str) -> dict | None:
    """The issue-queue repo for ONE proposal — the repository its part names."""
    from glyph.knowledge.improve import ProposalStore
    cur = next((x for x in ProposalStore(project_dir(project_id)).load() if x.id == pid), None)
    if cur is None:
        return None
    root, _err = await _root_for_proposal(project_id, cur)
    if not root:
        return None
    return await _issue_queue_repo(project_id, root)


#: Categories whose findings must never be published to a PUBLIC issue tracker. An issue saying
#: "SQL injection at src/db.py:42", with a permalink, filed before a fix exists, is a disclosure — and
#: Glyph would be making it autonomously. Responsible practice is a private advisory, which is the
#: owner's call; the work itself still proceeds, only the announcement is withheld.
_NEVER_PUBLIC = {"security", "dependencies"}


async def _may_file_publicly(project_id: str, slug: str, category: str) -> bool:
    """Whether this finding may become an issue on this repo's tracker."""
    if category not in _NEVER_PUBLIC:
        return True
    public = await _repo_manager().is_public(slug)
    if public is False:                       # a private tracker is fine — it's internal
        return True
    _autopilot_log(project_id, f"   → {category} finding NOT filed publicly (it would disclose the "
                               f"weakness before a fix exists) — fixing it quietly", kind="info")
    return False                              # None (unknown) is treated as public: fail safe


async def _ensure_work_issue(project_id: str, pid: str) -> int | None:
    """File the work item as a bot-authored issue BEFORE execution (deduping against open issues) and
    take the lease on it. Returns the issue number. Best-effort: a GitHub failure never blocks the fix."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.issues import (format_issue, find_duplicate_issue, issue_labels, label_names,
                                      LEASE_LABEL, GLYPH_LABEL, LABEL_COLOURS)
    repo = await _issue_repo_for_proposal(project_id, pid)
    if not repo:
        return None
    store = ProposalStore(project_dir(project_id))
    cur = next((x for x in store.load() if x.id == pid), None)
    if cur is None:
        return None
    slug, src = repo["slug"], (cur.source or {})
    number, url = src.get("issue_number"), src.get("issue_url")
    if not number and not await _may_file_publicly(project_id, slug, cur.category):
        return None                                 # fix it, but don't announce the weakness
    try:
        mgr = _repo_manager()
        if not number:                              # not filed yet → dedup against open issues, then file
            # The ref the permalinks are built against. The scan read the WORKING TREE, which for
            # a project with a nominated line is that line — so linking into the default branch
            # points at a file the line may have added or moved, or at a different version of it.
            title, body = format_issue(cur.to_dict(), repo_url=repo.get("url") or "",
                                       ref=(await _work_branch(project_id)
                                            or repo.get("default_branch") or ""))
            listing = await mgr.list_issues(slug, "open")
            # Only ever dedup against OUR OWN issues that no other proposal already owns. The matcher is
            # a loose fuzzy title match, so letting it hit a human's issue would mean autonomously
            # labelling and commenting on someone else's report — a hijack, not a dedup.
            taken = {(x.source or {}).get("issue_number") for x in store.load() if x.id != pid}
            mine = [i for i in (listing.get("issues") or [])
                    if i.get("number") not in taken and GLYPH_LABEL in label_names(i)] \
                if listing.get("ok") else []
            dup = find_duplicate_issue(title, mine)
            if dup:
                number = dup.get("number")
                url = f"{(repo.get('url') or '').rstrip('/')}/issues/{number}"
                _autopilot_log(project_id, f"   → linked existing issue #{number}")
            else:
                # Category + severity ride as real labels (what GitHub filters on), not body prose.
                labels = issue_labels(cur.to_dict()) + [LEASE_LABEL]
                for lbl in labels:
                    colour, desc = LABEL_COLOURS.get(lbl, ("ededed", ""))
                    await mgr.ensure_label(slug, lbl, colour, desc)
                res = await mgr.create_issue(slug, title, body, labels=labels)
                if not res.get("ok"):
                    _autopilot_log(project_id, f"   → could not file an issue: {res.get('error')}", kind="error")
                    return None
                url = res.get("issue_url") or ""
                number = _issue_number_from_url(url)
                _autopilot_log(project_id, f"📋 Filed issue #{number} — {cur.title}")
            props = store.load()                    # stamp the linkage so we never file it twice
            for x in props:
                if x.id == pid:
                    x.source = {**(x.source or {}), "issue_number": number, "issue_url": url}
            store.save(props)
        if number:                                  # take the lease (visible on GitHub while in flight)
            await mgr.label_issue(slug, number, add=[LEASE_LABEL], remove=[])
    except Exception as e:
        _autopilot_log(project_id, f"   → issue queue unavailable: {e}", kind="error")
        return None
    return number


async def _report_on_issue(project_id: str, pid: str, outcome: str) -> None:
    """Close the loop on the work item's issue: post the evidence and hand the lease back. `delivered`
    comments the gate result and drops the lease; anything else marks it for a human. Best-effort."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.issues import (delivered_comment, blocked_comment, LEASE_LABEL,
                                      NEEDS_HUMAN_LABEL, LABEL_COLOURS)
    repo = await _issue_repo_for_proposal(project_id, pid)
    if not repo:
        return
    cur = next((x for x in ProposalStore(project_dir(project_id)).load() if x.id == pid), None)
    number = ((cur.source if cur else {}) or {}).get("issue_number")
    if not cur or not number:
        return
    try:
        mgr = _repo_manager()
        if outcome == "delivered":
            await mgr.comment_issue(repo["slug"], number,
                                    delivered_comment(cur.to_dict(), "improve/autopilot"))
            await mgr.label_issue(repo["slug"], number, remove=[LEASE_LABEL])
        else:
            colour, desc = LABEL_COLOURS[NEEDS_HUMAN_LABEL]
            await mgr.ensure_label(repo["slug"], NEEDS_HUMAN_LABEL, colour, desc)
            await mgr.comment_issue(repo["slug"], number, blocked_comment(cur.to_dict()))
            await mgr.label_issue(repo["slug"], number, add=[NEEDS_HUMAN_LABEL], remove=[LEASE_LABEL])
        _autopilot_log(project_id, f"   → reported back on issue #{number}")
    except Exception as e:
        _autopilot_log(project_id, f"   → could not update issue #{number}: {e}", kind="error")


async def _close_work_issue(project_id: str, pid: str) -> None:
    """Close the work item's issue with a short deliverables summary. Best-effort."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.issues import LEASE_LABEL, delivered_comment
    repo = await _issue_repo_for_proposal(project_id, pid)
    if not repo:
        return
    cur = next((x for x in ProposalStore(project_dir(project_id)).load() if x.id == pid), None)
    number = ((cur.source if cur else {}) or {}).get("issue_number")
    if not cur or not number:
        return
    try:
        mgr = _repo_manager()
        await mgr.label_issue(repo["slug"], number, remove=[LEASE_LABEL])
        await mgr.close_issue(repo["slug"], number,
                              comment=delivered_comment(cur.to_dict()) + "\n\nMerged — closing.")
        _autopilot_log(project_id, f"   → closed issue #{number}")
    except Exception as e:
        _autopilot_log(project_id, f"   → could not close issue #{number}: {e}", kind="error")


async def _reconcile_issue_leases(project_id: str) -> None:
    """At shift start, release EVERY lease left behind by a crash/restart.

    Nothing can legitimately be in flight at shift start (no loop is running yet), and a proposal
    killed mid-run keeps its stale `in_progress` status forever — so trusting that status here would
    skip exactly the leases a crash leaves behind. Unconditional release is the only correct rule: the
    lease is re-taken by dispatch the moment work actually resumes."""
    from glyph.improve.issues import LEASE_LABEL
    mgr = _repo_manager()
    for _part, repo in await _issue_queue_repos(project_id):
        try:
            listing = await mgr.list_issues(repo["slug"], "open")
            if not listing.get("ok"):
                continue
            for iss in listing.get("issues") or []:
                names = [(l.get("name") if isinstance(l, dict) else str(l))
                         for l in (iss.get("labels") or [])]
                if LEASE_LABEL in names:
                    await mgr.label_issue(repo["slug"], iss["number"], remove=[LEASE_LABEL])
                    _autopilot_log(project_id,
                                   f"   → released a stale lease on {repo['slug']}#{iss['number']}")
        except Exception:
            continue          # one unreachable tracker must not hide the leases on the others


async def _preview_part_name(project_id: str, declared: str = "") -> str:
    """Which repository the app behind `preview_url` is in, as a part name ("" when there is only
    one, or when no part has a recognisable UI).

    `declared` is a surface's own `part` field, when the operator set one. It short-circuits every
    guess below — including the "several could be it" refusal — because a human's explicit statement
    about which repository serves a surface beats this function inferring one from a folder scan. A
    `declared` name that doesn't match any real part is not second-guessed here either: `_root_for`
    already refuses loudly ("no project directory") rather than silently substituting a guess, so
    trusting it costs nothing a wrong guess wouldn't already cost more quietly.

    The preview URL names ONE running app, so everything derived from browsing it — the health
    audit, the UX walk, the visual design review — belongs to one part. Recording which is not
    bookkeeping: a `health` proposal with no part is picked by the shift, refused by
    `dispatch_fix_run` ("no project directory") and skipped, so the audit and the per-route vision
    calls run every shift and pile up items nobody can ever work."""
    if declared.strip():
        return declared.strip()
    parts = await _project_repo_parts(project_id)
    if len(parts) <= 1:
        return parts[0].name if parts else ""
    with_ui = [p for p in parts if _detect_ui_area(p.root_dir)]
    if len(with_ui) == 1:
        return with_ui[0].name
    # Several could be it — a marketing site and a web app both hold .tsx — and the first one
    # registered is not evidence. Naming one would send a fix for a page it does not have into its
    # checkout and have the gate build and judge it there, which is worse than the loud refusal
    # `dispatch_fix_run` gives an item with no part. See `_root_for`'s own rule: a wrong guess is
    # invisible, a refusal is not.
    if with_ui:
        _autopilot_log(project_id, f"   → {len(with_ui)} repositories could be the previewed app "
                       f"— findings from it are left unassigned rather than guessed at", kind="error")
    return ""


def _area_in_part(part) -> str:
    """The area inside ONE part to scope an adopted issue's fix to, or "" when it has none."""
    return _detect_ui_area(part.root_dir) or next(iter(_detect_source_areas(part.root_dir)), "")


async def _autopilot_issue_area(project_id: str) -> tuple[str, str]:
    """The project-level area (`_area_root`'s addressing: `<part>/<path>`, unprefixed for a
    single-repository project) to scope an adopted issue's fix to, and the part name it lives in.

    `_detect_ui_area`/`_detect_source_areas` see one repository's folders — on a multi-repo project
    the UI (or any source) can live in a part other than the default one `_improve_root` used to
    resolve to, so EVERY part is considered, in order, until one has something detectable. The area
    string alone doesn't say which repository it's in once there's more than one, so the part name
    is returned alongside it for the caller to stamp onto the adopted Proposal — without that,
    `dispatch_fix_run` has no way to find the right checkout later and would refuse the fix outright."""
    parts = await _project_repo_parts(project_id)
    for part in parts:
        area = _detect_ui_area(part.root_dir)
        if area:
            return _project_path(part.name, area), part.name
    for part in parts:
        areas = _detect_source_areas(part.root_dir)
        if areas:
            return _project_path(part.name, areas[0]), part.name
    return "", ""


async def _autopilot_issue_refill(project_id: str) -> None:
    """INWARD: adopt open, human-filed issues as work items so they enter the same value-prioritised
    queue and the same gate as everything Glyph finds itself. Skips Glyph's own issues, anything already
    adopted, and anything the issue watcher already claimed (one owner per issue). Best-effort."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.issues import issue_to_proposal, is_glyph_authored, label_names, GLYPH_LABEL
    # EVERY part's tracker, and an issue is scoped to the repository it was filed on. Reading one
    # tracker meant the other three repositories' issues were never adopted; scoping them to
    # "whichever part has a detectable source folder first" would have been worse — a fix for an
    # issue about the marketing site dispatched into the API's checkout.
    parts = {p.name: p for p in await _project_repo_parts(project_id)}
    queues = await _issue_queue_repos(project_id)
    if not queues:
        return
    # The watcher's watermark is only a mutual-exclusion device: consult it just when the watcher is
    # actually live, otherwise its historic baseline (which marks the ENTIRE open backlog processed on
    # first tick) would permanently hide every issue from the queue.
    watcher_live = False      # the old watcher is gone (2026-11-28); the issue desk keeps its own rows
    mgr = _repo_manager()
    store = ProposalStore(project_dir(project_id))
    for part_name, repo in queues:
        slug = repo["slug"]
        part = parts.get(part_name)
        # A subjective proposal with no area is refused by dispatch, so an issue can only be adopted
        # if THIS repository has a real source folder to scope a fix to.
        inner = _area_in_part(part) if part else ""
        if not inner:
            continue
        area = _project_path(part_name, inner)
        try:
            listing = await mgr.list_issues(slug, "open")
            if not listing.get("ok"):
                continue
            # Identity is the proposal id, which `issue_proposal_id` already builds from
            # (slug, number). A bare number cannot serve: issue numbers restart at 1 in every
            # repository, so #3 adopted from the first tracker permanently hid #3 in all the others.
            from glyph.improve.issues import issue_proposal_id
            known = {p.id for p in store.load()}
            fresh, claim = [], []
            for iss in (listing.get("issues") or []):
                if len(fresh) >= 5:                               # bounded per refill, AFTER filtering
                    break
                number = iss.get("number")
                if number is None or issue_proposal_id(slug, number) in known:
                    continue                                      # already adopted (any status)
                if GLYPH_LABEL in label_names(iss):
                    continue                                      # our own filed work — cheap check, no fetch
                if watcher_live and await app.state.db.is_github_issue_processed(slug, number):
                    continue                                      # the watcher owns this one
                detail = await mgr.read_issue(slug, number)       # list_issues carries no body
                if not detail.get("ok"):
                    continue                                      # can't confirm authorship → fail CLOSED
                body = (detail.get("issue") or {}).get("body") or ""
                if is_glyph_authored(body):
                    continue                                      # pre-label Glyph issue → still ours
                url = f"{(repo.get('url') or '').rstrip('/')}/issues/{number}"
                p = issue_to_proposal({**iss, "body": body}, slug, url, area=area)
                if p:
                    p.part = part_name   # the area is `<part>/<path>` — stamp which repository it names
                    fresh.append(p)
                    claim.append(number)
            if fresh:
                # Persist FIRST, then claim: a crash between the two must re-offer the issue, never lose it.
                store.add_new(fresh)
                for number in claim:
                    await app.state.db.mark_github_issue_processed(slug, number)
                _autopilot_log(project_id, f"📥 Adopted {len(fresh)} GitHub issue(s) from {slug}: "
                               + "; ".join(f"#{(p.source or {}).get('issue_number')} {p.title}"
                                           for p in fresh[:3]))
        except Exception as e:
            _autopilot_log(project_id, f"   → could not read {slug}'s issue queue: {e}", kind="error")


async def _autopilot_uxwalk_refill(project_id: str) -> None:
    """Autonomously walk the running site's key routes and visually review each (once per shift) so the
    deeper UX sense happens on its own, not only behind a button. Needs a surface (or the legacy
    preview URL); conservative route cap to bound the per-route vision cost; best-effort. Findings land
    as route-scoped `health` proposals (audit_kind='ux')."""
    from glyph.improve.design_review import _VISUAL
    surface, accounts = await _autopilot_surface(project_id)
    if surface is None:
        _autopilot_log(project_id, "   → UX-walk enabled but no surface (or preview URL) set "
                       "— skipping", kind="error")
        return
    try:
        # fewer routes than on-demand (vision is heavy) and skip "/" — the subjective design review
        # already vision-reviews the homepage each shift, so re-walking it would be pure duplication.
        await _uxwalk_core(project_id, surface.url, set(_VISUAL), cap=4, drop_home=True,
                           accounts=accounts, account=surface.account, part=surface.part)
    except SignInRefused as e:
        # `replace_audit_kind` REPLACES — walking the login page would delete the real UX findings.
        _autopilot_log(project_id, f"   → could not sign in to {surface.name}: {e.reason} "
                       "— leaving the previous findings alone", kind="error")
    except Exception as e:
        _autopilot_log(project_id, f"   → UX-walk failed: {e}", kind="error")


async def _autopilot_journey_refill(project_id: str) -> None:
    """Drive this project's declared journeys once per shift. Findings land as `health` proposals
    (audit_kind='journey') and gate nothing.

    No switch to check any more (Task 8 removed it — no project could ever discover a per-project
    toggle in time to turn it on before it needed one). What used to be the switch's job — staying
    quiet on the vast majority of projects that have never declared a journey — is done by checking
    for declared journeys FIRST, cheaply (`load_journeys` reads one directory), before ever asking
    for a surface: a project with none is not misconfigured (`journeys/model.py`) and earns no
    log line, exactly as it earns none from the on-demand button (`_journeys_core`)."""
    from glyph.journeys.model import load_journeys
    root = await _improve_root(project_id)
    journeys, _problems = load_journeys(root) if root else ([], [])
    if not journeys:
        return
    cfg = await app.state.db.get_journeys(project_id)
    surface, accounts = await _autopilot_surface(project_id)
    if surface is None:
        _autopilot_log(project_id, "   → journeys declared but no surface (or preview URL) set "
                       "— skipping", kind="error")
        return
    if cfg.get("surface_name"):
        named, err = await _surface_for(project_id, str(cfg["surface_name"]))
        if named is None:
            _autopilot_log(project_id, f"   → {err} — skipping the journeys", kind="error")
            return
        surface = named
    surface = _journey_surface(surface, cfg)
    try:
        await _journeys_core(project_id, surface, accounts)
    except SignInRefused as e:
        # `replace_audit_kind` REPLACES — a journey run of the login page would delete the real ones.
        _autopilot_log(project_id, f"   → could not sign in to {surface.name}: {e.reason} "
                       "— leaving the previous findings alone", kind="error")
    except Exception as e:                              # noqa: BLE001 — best-effort, like every refill
        _autopilot_log(project_id, f"   → the journeys failed: {e}", kind="error")


async def _autopilot_subjective_refill(project_id: str, root: str, reviewed: set, cats: set) -> None:
    """Generate fresh subjective proposals in the enabled `cats`: an LLM review of each auto-detected
    top-level source folder — so proposals are ALWAYS scoped to a real folder, never area='' → they
    can be auto-fixed — plus one visual design review scoped to the primary source folder when a
    preview URL is set. Each area is reviewed AT MOST ONCE per session (the working tree doesn't
    change between refills). Best-effort.

    EVERY part, and each area addressed project-level as `<part>/<path>` with `part` stamped on the
    proposal. Reviewing one repository meant three of four were never code-reviewed at all — and,
    worse, the proposals it did produce carried no part, so `dispatch_fix_run` refused every one of
    them: four categories generated board items each shift that could never be worked. The prefixed
    address also keeps `replace_area` honest, since it matches on the area string alone and two
    parts routinely share a folder name.

    Every suggestion is a model's opinion, so it goes through the second check and the attention
    cap before it is listed (`_second_check`, `_list_checked`)."""
    from glyph.knowledge.improve import ProposalStore, novel_for_area
    from glyph.improve.review import make_reviewer
    review_cats = cats & {"ui", "ux", "design", "improvement"}
    if not review_cats:
        return
    store = ProposalStore(project_dir(project_id))
    # (part, inner area, project-level label) across every repository, capped in TOTAL — a shift's
    # review budget is per shift, not per repository.
    todo: list[tuple] = []
    for part in await _project_repo_parts(project_id):
        for inner in _detect_source_areas(part.root_dir):
            label = _project_path(part.name, inner)
            if label not in reviewed:
                todo.append((part, inner, label))
    todo = todo[:6]
    util = LLM_SETTINGS.get("utility_model") or LLM_SETTINGS.get("model")
    reviewer = make_reviewer(build_llm(util))
    for part, inner, label in todo:
        reviewed.add(label)
        try:
            _autopilot_log(project_id, f"👀 Reviewing {label}…")
            props = await reviewer(label, _read_area_code(part.root_dir, inner), list(review_cats))
            for prop in props:
                prop.part = part.name    # without it dispatch refuses the fix outright
                prop.found_by = prop.found_by or "model"
            if not props:
                # Nothing found this time: the area's earlier suggestions are replaced by nothing,
                # as they always were — there is nothing to check.
                store.clear_area(label, review_cats, visual=False, part=part.name or None)
                continue
            # A model's opinion: through the second check, then the cap. The area's earlier
            # `proposed` items are cleared first so a re-review does not pile up.
            # `part.name or None` — a single-repository project names its part "" (see
            # `_resolve_project_parts`), and passing that as a namespace stopped the fuzzy-title guard from
            # seeing agent-filed items, which carry the part ROW's name. Every shift then added
            # another copy of the same recommendation. None means "any part", the old behaviour.
            ns = part.name or None
            listable, _held, result = await _second_check(project_id, props)
            written, held = _list_checked(
                project_id, props, listable, result,
                clear=lambda st, _l=label, _ns=ns: st.clear_area(_l, review_cats, visual=False, part=_ns),
                novel=lambda kept, fresh, _l=label, _ns=ns: novel_for_area(kept, _l, fresh, _ns))
            _autopilot_log(project_id, _checked_line(label, written, held, result),
                           **({"kind": "error"} if result.failed else {}))
        except Exception:
            continue
    # Visual design review — scoped to the detected UI folder (a whole-app screenshot review scoped to
    # the wrong/arbitrary folder can never land). Runs when any visual category (ui/ux/design) is enabled
    # and a preview URL is set; skipped (not mis-scoped) when no UI folder is identifiable.
    from glyph.improve.design_review import _VISUAL
    visual_cats = cats & _VISUAL
    # Through the surface, not `preview_url` — see `_autopilot_surface`. The shift must review the
    # same URL the Design review button does, or the two disagree about what "the app" even is.
    surface, accounts = await _autopilot_surface(project_id)
    url = surface.url if surface else ""
    if visual_cats and url and "__design__" not in reviewed:
        reviewed.add("__design__")
        # The preview URL names ONE running app, so the design review stays scoped to one part —
        # but which one has to be recorded, or the fix is refused like the code reviews were.
        _pname = await _preview_part_name(project_id, declared=surface.part)
        design_part = next((pt for pt in await _project_repo_parts(project_id)
                            if pt.name == _pname and _detect_ui_area(pt.root_dir)), None)
        design_area = _project_path(design_part.name, _detect_ui_area(design_part.root_dir)) \
            if design_part else ""
        if not design_area:
            _autopilot_log(project_id, "   → no UI folder detected — skipping visual design review")
        else:
            try:
                _autopilot_log(project_id, f"🎨 Design review of {design_area} — screenshotting {url}…")
                shots = await _capture_design(url, accounts=accounts, account=surface.account)
                if shots:
                    from glyph.improve.design_review import make_design_reviewer
                    props = await make_design_reviewer(build_llm())(design_area, url, shots, list(visual_cats))
                    for prop in props:
                        prop.part = design_part.name
                    dns = design_part.name or None
                    if not props:
                        store.clear_area(design_area, visual_cats, visual=True, part=dns)
                    else:
                        # A model's reading of screenshots: through the second check, then the cap.
                        listable, _held, result = await _second_check(project_id, props)
                        written, held = _list_checked(
                            project_id, props, listable, result,
                            clear=lambda st: st.clear_area(design_area, visual_cats, visual=True,
                                                           part=dns),
                            novel=lambda kept, fresh: novel_for_area(kept, design_area, fresh, dns))
                        _autopilot_log(project_id, _checked_line(f"the design of {design_area}",
                                                                 written, held, result),
                                       **({"kind": "error"} if result.failed else {}))
                else:
                    _autopilot_log(project_id, "   → could not load the preview URL — skipped", kind="error")
            except SignInRefused as e:
                # `replace_area` REPLACES this area's design findings — reviewing the login page
                # would delete them and file whatever the login page happens to look like.
                _autopilot_log(project_id, f"   → could not sign in to {surface.name}: {e.reason} "
                               "— leaving the previous design findings alone", kind="error")
            except Exception:
                pass


def _autopilot_deps(project_id: str, root: str):
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.dispatch import dispatch_fix_run, dispatch_initiative_build
    from glyph.improve.scan import scan_project, scan_solution
    from glyph.improve.merge import deliver_to_branch
    store_dir = project_dir(project_id)

    async def _root_of(p: dict) -> str | None:
        """The repository THIS proposal belongs to. `root` is only the shift's starting point — on a
        solution each item is worked, delivered and merged in its own part, and the same resolution
        the Fix button uses is the one that must apply here, or an unattended loop commits to the
        wrong checkout invisibly."""
        from glyph.knowledge.improve import Proposal
        resolved, _err = await _root_for_proposal(project_id, Proposal.from_dict(p))
        return resolved or (root if not await app.state.db.list_parts(project_id) else None)

    reviewed: set = set()          # source areas already reviewed THIS session (see subjective refill)
    initiative_scan = {"done": False}   # goal-gap find runs at most once per session (vision + browser)
    audit_scan = {"done": False}        # the self-run product audit runs at most once per session
    uxwalk_scan = {"done": False}       # the multi-route visual UX-walk runs at most once per session
    journey_scan = {"done": False}      # the declared browser journeys run at most once per session

    async def _enabled() -> set:
        cats = (await app.state.db.get_autopilot(project_id)).get("categories")
        return set(_AUTOPILOT_ALL) if cats is None else set(cats)   # None = default all; [] = explicitly none

    def _proposed():
        # What the loop could take: a finding that needs a Plan is the person's, so a refill that
        # only added those added nothing to run. The same rule `pick` applies (`loop_can_take`).
        # And, like `pick`, only what serves the business picture when there is one.
        from glyph.improve.dispatch import loop_can_take
        from glyph.improve.serves import worth_working
        from glyph.knowledge.business_picture import PictureStore
        try:
            picture = PictureStore(store_dir).load()
        except Exception:                                   # noqa: BLE001 — no picture: gate off
            picture = None
        return [p for p in ProposalStore(store_dir).load() if p.status == "proposed"
                and loop_can_take(p) and worth_working(p, picture)]

    withheld_said = {"n": 0}            # the last withheld count the feed was told, so it is said once

    async def pick(exclude: set, skipped_lanes: set):
        from glyph.improve.dispatch import loop_can_take
        from glyph.improve.prioritize import value_score
        from glyph.improve.serves import serves_rank, worth_working
        from glyph.knowledge.business_picture import PictureStore
        cats = await _enabled()
        all_props = ProposalStore(store_dir).load()
        # Review-queue cap: don't build more initiatives while INITIATIVE_REVIEW_CAP already await review.
        awaiting = sum(1 for p in all_props if p.category == "initiative" and p.status == "review")
        blocked = set(skipped_lanes)

        def _open(p) -> bool:
            # A lane is one category in one repository — the unit the watchdog skips.
            if (p.category, p.part or "") in blocked:
                return False
            return not (p.category == "initiative" and awaiting >= INITIATIVE_REVIEW_CAP)

        try:
            picture = PictureStore(project_dir(project_id)).load()
        except Exception:                                   # noqa: BLE001 — no picture: gate off
            picture = None
        # A finding too large for one pull request is the person's to Plan, never a fix to run
        # unattended — dispatching it would only be refused, after the work issue was leased.
        fresh = [p for p in all_props
                 if p.status == "proposed" and p.id not in exclude
                 and p.category in cats and _open(p) and loop_can_take(p)]
        # What is worth STARTING is what serves the business picture (improve/serves.py). With no
        # ready picture the gate is off — a project without one behaves exactly as before.
        worth = [p for p in fresh if worth_working(p, picture)]
        withheld = len(fresh) - len(worth)
        if withheld and withheld != withheld_said["n"]:
            _autopilot_log(project_id, f"   → withheld {withheld} — they serve nothing in the "
                                       "business picture")
        withheld_said["n"] = withheld
        # A gauntlet continuation is work ALREADY BUILT going another round — not new work. The
        # review-queue cap exists to stop piling up unreviewed features, so it must not block a
        # continuation, or an `improving` initiative would sit forever with its branch unfinished.
        # Nor does the picture gate: it gates starting work, never finishing it.
        chosen = [p for p in all_props
                  if p.status == "improving" and p.id not in exclude and p.category in cats] + worth
        if not chosen:
            return None
        from glyph.steward.outcomes import OutcomeStore, outcome_bias
        bias = outcome_bias(OutcomeStore(project_dir(project_id)).load())   # learn from accept/reject history
        # Continuations first: they hold a real branch mid-improvement, so finishing one beats starting
        # something new — abandoning one because something else scores higher isn't thrift, it's waste
        # plus a dangling branch left behind. Then a broken build (nothing else can be honestly
        # verified while it is red), then what the item serves, then its value.
        ranked = []
        for p in chosen:
            d = p.to_dict()
            rank = serves_rank(p)
            ranked.append(((p.status == "improving", p.category == "build", rank,
                            value_score(d, rank, bias)), d))
        ranked.sort(key=lambda kv: kv[0], reverse=True)
        return ranked[0][1]

    async def dispatch(p: dict):
        # Mark it autopilot-dispatched in the ledger (persists across restarts) so reclaim knows this
        # proposal is autopilot's to deliver — and never sweeps up a manually-run fix.
        props = ProposalStore(store_dir).load()
        for x in props:
            if x.id == p["id"]:
                x.source = {**(x.source or {}), "autopilot_dispatched": True}
        ProposalStore(store_dir).save(props)
        await app.state.db.set_autopilot(project_id, current_id=p["id"])   # show what's being worked
        is_initiative = p.get("category") == "initiative"
        _autopilot_log(project_id, f"{'🚧 Building initiative' if is_initiative else '🔧 Working on'}: "
                       f"{p.get('title', p['id'])}")
        # Issue-first: the work item exists as a bot-authored issue (with a visible lease) BEFORE any
        # code is touched, so the queue is durable + reviewable where the team already works.
        await _ensure_work_issue(project_id, p["id"])
        if is_initiative:
            disp = await dispatch_initiative_build(app.state.db, app.state.engine, project_id, p["id"],
                                                   run_command=_run_command, unattended=True)
        else:
            # Autopilot IS the unattended case: the user started a shift and left. Every
            # human-in-the-loop gate in the run answers itself from here on — see UNATTENDED_GATES.
            disp = await dispatch_fix_run(app.state.db, app.state.engine, project_id, p["id"],
                                          run_command=_run_command, unattended=True)
        if disp.get("session_id"):
            _autopilot_log(project_id, f"   → {'building' if is_initiative else 'fix running'} (watch it live)",
                           session_id=disp["session_id"])
        elif not disp.get("ok"):
            _autopilot_log(project_id, f"   → skipped: {disp.get('error', disp.get('status'))}", kind="error")
            # The lease was taken above; the loop skips wait_terminal on a refusal, so hand the item
            # back HERE or the issue would keep a claim Glyph isn't honouring, with no explanation.
            if disp.get("status") != "dirty":
                _stamp(p["id"], manual_reason=disp.get("error") or disp.get("status") or "dispatch refused")
                await _report_on_issue(project_id, p["id"], "blocked")
        return disp

    async def wait_terminal(p: dict):
        # poll the ledger until this proposal is terminal (self-repair churns proposed→in_progress
        # meanwhile). Generous cap (~2h) so a long queue can't prematurely fail it; reclaim() is the
        # safety net that still merges a fix delivered after the cap. A poll made while a video
        # holds a model server is not counted: no chat call on it can move, the fix's included.
        from glyph.media import gate as _media_gate
        polls = 0
        while polls < AUTOPILOT_WAIT_POLLS:
            cur = next((x for x in ProposalStore(store_dir).load() if x.id == p["id"]), None)
            if cur is None:
                _autopilot_log(project_id, "   ✗ gate: proposal vanished", kind="error")
                return "failed"
            if cur.status in ("delivered", "failed", "needs_manual"):
                icon = {"delivered": "✓ gate passed", "failed": "✗ gate failed",
                        "needs_manual": "⚠ needs manual review"}[cur.status]
                _autopilot_log(project_id, f"   {icon}: {p.get('title', p['id'])}",
                               kind="success" if cur.status == "delivered" else "error")
                if cur.status != "delivered":
                    # hand the item back on its issue, with WHY the gate refused it (delivered items
                    # are reported after they actually land on the branch — see deliver()).
                    await _report_on_issue(project_id, p["id"], "blocked")
                return cur.status
            await asyncio.sleep(AUTOPILOT_POLL_S)
            if not _media_gate.any_waiting():
                polls += 1
        # Giving up has to mean giving up. This stamped a reason and returned, leaving the run going,
        # the checkout on its fix branch, and the proposal still `in_progress` — so `_lease_is_live`
        # went on reporting a live fix and every later dispatch in that repository was refused with
        # "another fix is using this repository right now". Observed live: one over-long fix, and the
        # rest of a 79-item board never worked.
        _autopilot_log(project_id, "   ✗ gate: timed out waiting for the fix", kind="error")
        cur = next((x for x in ProposalStore(store_dir).load() if x.id == p["id"]), None)
        sid = ((cur.source if cur else {}) or {}).get("fix_session_id")
        if sid:
            app.state.engine.request_stop(sid)   # stop the run we have stopped waiting for
            _autopilot_log(project_id, "   → stopped the run and released the repository")
        _stamp(p["id"], manual_reason="timed out waiting for the fix to finish")
        # …and out of `in_progress`, or the lease outlives the run that held it.
        ProposalStore(store_dir).set_status(p["id"], "needs_manual")
        await _report_on_issue(project_id, p["id"], "blocked")     # never leave the lease hanging
        return "failed"

    def _stamp(pid: str, **marks):
        # await-free read-modify-write of one proposal's source (atomic w.r.t. the event loop).
        props = ProposalStore(store_dir).load()
        for p in props:
            if p.id == pid:
                p.source = {**(p.source or {}), **marks}
        ProposalStore(store_dir).save(props)

    async def _ship_one(pid: str) -> bool:
        """Ship mode: open this fix's PR and merge it. Returns True when the item is finished here.

        False means "not shipped" and the caller falls back to branch delivery — a repository that
        has not been opted in, or a PR that would not merge, is not a failure of the shift. The
        reason is logged and put on the issue, and the loop moves to the next item, which is the
        whole point of an unattended pass."""
        if (await app.state.db.get_autopilot(project_id)).get("delivery") != "ship":
            return False
        cur = next((x for x in ProposalStore(store_dir).load() if x.id == pid), None)
        if cur is None or cur.status != "delivered":
            return False
        from glyph.improve.ship import may_ship, ship_fix
        proposal_root = await _root_of(cur.to_dict())
        repo = await _github_repo_for_project(project_id, proposal_root or "") if proposal_root else None
        allowed, why = may_ship(repo)
        if not allowed:
            _autopilot_log(project_id, f"   ↪ not shipping '{cur.title}': {why} — delivering to the "
                           f"branch instead")
            return False
        async with _repo_lock((repo or {}).get("local_path") or proposal_root):
            res = await ship_fix(_repo_manager(), repo, cur.to_dict(), run_command=_run_command,
                                 base_branch=await _work_branch(project_id))
        if res.get("pr_url"):
            _stamp(pid, pr_url=res["pr_url"])
        if not res.get("merged"):
            _autopilot_log(project_id, f"   ⚠ '{cur.title}': {res.get('reason', 'could not ship it')}",
                           kind="error")
            if res.get("pr_url"):
                # The PR is open and reviewable — a good place for it to wait for a person. Say so
                # on the issue and finish the item HERE, or branch delivery would push the same
                # commits a second time.
                ProposalStore(store_dir).set_status(pid, "pr_open")
                _stamp(pid, autopilot_delivered=True,
                       manual_reason=f"its PR is open but wasn't merged ({res.get('reason', '')})")
                await _report_on_issue(project_id, pid, "blocked")
                return True
            if res.get("pushed"):
                # The branch reached the remote but has no PR. Stacking the same commits onto
                # improve/autopilot as well would land the work twice and leave an orphan branch on
                # origin that nothing points at. Hand it over instead.
                _stamp(pid, autopilot_delivered=True, manual_reason=(
                    f"its branch is pushed but no PR could be opened ({res.get('reason', '')}) "
                    f"— open one from the board when ready"))
                await _report_on_issue(project_id, pid, "blocked")
                return True
            return False                                   # nothing was pushed → the branch still works
        ProposalStore(store_dir).set_status(pid, "merged")
        _stamp(pid, autopilot_delivered=True)
        _record_outcome(project_id, pid, accepted=True)     # shipped → accepted
        _autopilot_log(project_id, f"🚀 Merged '{cur.title}' — {res['pr_url']}", kind="success")
        if res.get("reason"):
            _autopilot_log(project_id, f"   ⚠ {res['reason']}", kind="error")
        return True

    async def _deliver_one(pid: str):
        if await _ship_one(pid):
            return
        cur = next((x for x in ProposalStore(store_dir).load() if x.id == pid), None)
        src = cur.source if cur else {}
        # not deliverable / already on the branch / already found un-mergeable (don't retry it forever).
        if cur is None or cur.status != "delivered" or src.get("autopilot_delivered") or src.get("deliver_blocked"):
            return
        proposal_root = await _root_of(cur.to_dict())
        if not proposal_root:
            _stamp(pid, deliver_blocked="no repository recorded", manual_reason=(
                "this item doesn't say which repository it belongs to — a fresh scan will record it"))
            _autopilot_log(project_id, f"   ⚠ '{cur.title}' doesn't say which repository it belongs "
                           f"to — skipped", kind="error")
            await _report_on_issue(project_id, pid, "blocked")
            return
        # hold the engine's git lock so this branch merge never interleaves with a session's git ops.
        async with _repo_lock(proposal_root):
            res = await deliver_to_branch(proposal_root, cur.to_dict(), run_command=_run_command)
        if res.get("halt"):
            # HEAD could not be restored to the user's branch — stop. Raising bubbles to _run_autopilot.
            raise RuntimeError(res.get("reason", "autopilot delivery could not restore the branch"))
        if res.get("ok"):
            _stamp(pid, autopilot_delivered=True, delivered_root=proposal_root,
                   delivered_at=datetime.now(timezone.utc).isoformat())
            await app.state.db.set_autopilot(project_id, branch="improve/autopilot")
            _autopilot_log(project_id, "📦 Delivered to improve/autopilot", kind="success")
            await _report_on_issue(project_id, pid, "delivered")   # evidence on the issue + lease back
        elif res.get("reason"):
            # It couldn't stack on the shared branch (usually a conflict with another accepted fix). Mark
            # it so reclaim() stops retrying it EVERY iteration (the source of the log spam). The fix is
            # still valid on its own branch — the user can merge it from the board (into their branch).
            _stamp(pid, deliver_blocked=res["reason"], manual_reason=(
                f"the fix is verified on its own branch but couldn't auto-stack on improve/autopilot "
                f"({res['reason']}) — merge it from the board when ready"))
            _autopilot_log(project_id, f"   ⚠ '{cur.title}' couldn't auto-stack on improve/autopilot "
                           f"({res['reason']}) — merge it from the board when ready", kind="error")
            await _report_on_issue(project_id, pid, "blocked")     # hand the lease back with the reason

    async def deliver(p: dict):
        # An initiative is a feature the HUMAN gates: it's built on its own branch — don't merge it,
        # just flip it to "review" so it surfaces on the board with Accept/Reject. (Phase 2 will boot the
        # branch + capture before/after screenshots here.)
        if p.get("category") == "initiative":
            src = p.get("source", {})
            labels = await _capture_initiative_shots(project_id, await _root_of(p) or root,
                                                     src.get("initiative_branch", ""),
                                                     src.get("orig_branch", ""))
            # The gauntlet judges the REAL artifact we just captured against the reference bar. Only
            # 'continue' re-opens the work; accept/stop both hand it to the human.
            after = [{"label": l, "data_url": f"data:image/png;base64,{b}"}
                     for l, b in ((l, _initiative_shot_b64(p["id"], l)) for l in labels)
                     if b and l.startswith("after")]
            decision = await _gauntlet_round(project_id, p["id"], after)
            if decision["action"] == "continue":
                props = ProposalStore(store_dir).load()
                for x in props:
                    if x.id == p["id"]:
                        # NOT "proposed": that means "an idea nobody has built yet", and the initiative
                        # refill DELETES those — which would orphan the branch this round just built.
                        # `improving` says what it is: built, on its branch, going round again. The
                        # board offers Accept/Reject on it too, so stopping mid-gauntlet never strands
                        # finished work.
                        x.status = "improving"
                        if labels:
                            x.source = {**(x.source or {}), "review_shots": labels}
                ProposalStore(store_dir).save(props)
                _autopilot_log(project_id, f"   → another gauntlet round on '{p.get('title', p['id'])}'")
                return
            props = ProposalStore(store_dir).load()
            for x in props:
                if x.id == p["id"]:
                    x.status = "review"
                    if labels:
                        x.source = {**(x.source or {}), "review_shots": labels}
            ProposalStore(store_dir).save(props)
            _autopilot_log(project_id, f"🎁 Built '{p.get('title', p['id'])}' on its branch — ready for "
                           f"your review", kind="success")
            _stamp(p["id"], manual_reason="built on its own branch — accept or reject it from the board")
            await _report_on_issue(project_id, p["id"], "blocked")   # human-gated → hand the lease back
            return
        await _deliver_one(p["id"])

    async def reclaim():
        # Merge any fix that reached `delivered` but wasn't put on the branch yet — a wait_terminal
        # timeout OR a restart between gate-pass and delivery. Scoped by the persistent
        # `autopilot_dispatched` marker so it never sweeps up a manually-run fix, and survives restarts.
        for p in ProposalStore(store_dir).load():
            src = p.source or {}
            if (p.status == "delivered" and src.get("autopilot_dispatched")
                    and not src.get("autopilot_delivered") and not src.get("deliver_blocked")):
                await _deliver_one(p.id)

    async def refill():
        cats = await _enabled()
        before = len(_proposed())
        # pick() just ran (the loop only refills after it returns None), and pick() returns None only
        # when nothing is left that the loop itself can take. The board need not be empty: a
        # finding waiting for the person's Plan stays on it — so say what is true, not "empty".
        _autopilot_log(project_id, "🔍 Nothing left the loop can take — scanning for new work…")
        verifiable = cats & _AUTOPILOT_VERIFIABLE
        swept_count = 0
        if verifiable:
            try:
                from glyph.improve.sweeps import SweepStore
                # Every repository, in ONE pass. `replace_for_categories` drops all `proposed`
                # findings in these categories before writing the fresh set, so scanning part by
                # part and saving each time would wipe the part scanned just before it.
                parts = [(str(x.get("name") or ""), str(x.get("root_dir") or ""))
                         for x in await app.state.db.list_parts(project_id)]
                parts = [(n, r) for n, r in parts if r]
                markers = SweepStore(store_dir).load()
                # Autopilot re-scans on every idle round — without this, a swept bugfix/security
                # pile would come straight back the next time the board emptied, defeating the
                # marker the operator just set.
                if parts:
                    changed = await _sweep_changed_files(markers, parts, verifiable)
                    result = await scan_solution(parts, verifiable, _run_command, changed_files=changed)
                else:
                    changed = await _sweep_changed_files(markers, [("", root)], verifiable)
                    result = await scan_project(root, verifiable, _run_command, changed_files=changed)
                swept_count = result.dropped_swept
                ProposalStore(store_dir).replace_for_categories(verifiable, result.proposals)
            except Exception:
                pass
        await _autopilot_subjective_refill(project_id, root, reviewed, cats)
        if "initiative" in cats and not initiative_scan["done"]:
            initiative_scan["done"] = True            # once per session (heavy: vision + browser)
            await _autopilot_initiative_refill(project_id, root)
        if "health" in cats and not audit_scan["done"]:
            audit_scan["done"] = True                 # once per session — the browser audit is heavy
            await _autopilot_audit_refill(project_id)
        if "health" in cats and not uxwalk_scan["done"]:
            uxwalk_scan["done"] = True                # once per session — per-route vision is heavier still
            await _autopilot_uxwalk_refill(project_id)
        if "health" in cats and not journey_scan["done"]:
            journey_scan["done"] = True               # once per session — each journey drives the browser twice
            await _autopilot_journey_refill(project_id)
        if "issue" in cats:
            await _autopilot_issue_refill(project_id)  # cheap + every round: humans file issues mid-shift
        added = max(0, len(_proposed()) - before)
        # An unattended shift is exactly where a sweep's suppression matters most — nobody is
        # watching the board interactively — so this log line is the only place that could ever say
        # it happened. Without `swept_count` here, a fully-swept category reads identically to a
        # clean one: "nothing new", forever.
        swept_note = f" ({swept_count} suppressed by a sweep marker)" if swept_count else ""
        _autopilot_log(project_id,
                       f"   → found {added} new item(s){swept_note}" if added else f"   → nothing new{swept_note}")
        return added

    holder: dict = {}

    async def on_state(state: str, error: str = ""):
        ap = holder.get("ap")
        await app.state.db.set_autopilot(project_id, state=state, last_error=error,
                                         fixed=ap.fixed if ap else 0, failed=ap.failed if ap else 0)
        if state == "idle":
            _autopilot_log(project_id, "💤 Idle — nothing left the loop can take")
        elif state == "paused" and error:
            _autopilot_log(project_id, f"⏸ Paused: {error}", kind="error")
        # A shift is ending → the Steward's standup: summarise what it did + what now needs the human,
        # to the feed, and push a notification when there's something to act on (never spam a quiet shift).
        if state in ("idle", "paused"):
            try:
                await _post_shift_report(project_id, store_dir,
                                         await app.state.db.get_autopilot(project_id))
            except Exception as e:
                print(f"Glyph: shift report skipped: {e}")
        hub.broadcast({"type": "autopilot", "project_id": project_id,
                       **(await app.state.db.get_autopilot(project_id))})

    async def note(msg: str):
        _autopilot_log(project_id, msg)

    return pick, dispatch, wait_terminal, deliver, reclaim, refill, on_state, note, holder


async def _run_autopilot(project_id: str, root: str) -> None:
    from glyph.improve.autopilot import Autopilot
    pick, dispatch, wait_terminal, deliver, reclaim, refill, on_state, note, holder = _autopilot_deps(project_id, root)
    ap = Autopilot(pick=pick, dispatch=dispatch, wait_terminal=wait_terminal, deliver=deliver,
                   reclaim=reclaim, refill=refill, on_state=on_state, note=note)
    holder["ap"] = ap
    try:
        await ap.run()
    except asyncio.CancelledError:
        await on_state("paused", error="paused")
        raise
    except Exception as e:
        await on_state("paused", error=f"autopilot error: {e}")
    finally:
        _autopilot_tasks.pop(project_id, None)


class AutopilotAction(BaseModel):
    action: str          # play | pause


async def _start_autopilot_shift(project_id: str) -> dict:
    """Start one autopilot shift for a project — the shared body behind the manual Play button AND the
    Steward daemon's scheduled shifts. Idempotent (never spawns two loops), recovers its own leftover,
    pulls latest for GitHub projects, and refuses on the user's own dirty tree. Returns {ok, state|error}."""
    if project_id in _autopilot_tasks:
        return {"ok": True, "state": "running"}              # already running/reserved — idempotent
    _autopilot_tasks[project_id] = None                      # reserve the slot SYNCHRONOUSLY (pre-await)
    try:                                                     # so a double-start can't spawn two loops
        # A shift covers EVERY repository of the solution. It used to be handed one root and scan,
        # refill and deliver into it for its whole life — which on a multi-repo project meant the
        # other parts' work was never found, so a project with 2+ parts was refused outright rather
        # than silently picking the default one. That refusal is no longer needed: a proposal now
        # records its own part, so each one resolves its repository at the moment it is worked
        # (`_root_for_proposal`), and the shift itself needs no single root at all.
        parts = await _project_repo_parts(project_id)
        roots = [pt.root_dir for pt in parts if pt.root_dir]
        if not roots:
            _autopilot_tasks.pop(project_id, None)
            return {"ok": False, "error": "set a project folder first"}
        root = roots[0]          # only a starting point for the part-less fallbacks below
        # Auto-recover the autopilot's OWN leftover (a prior run's fix branch left dirty) so a killed
        # run can't block the next start. Refuses only if the dirt is on the user's own branch — and
        # it checks EVERY repository, because a shift that starts on a dirty sibling would discover
        # that only when it first tried to work there, several fixes in.
        _part_of = {pt.root_dir: pt.name for pt in parts}
        recovered: list[str] = []
        for _root in roots:
            async with _repo_lock(_root):
                recover = await _autopilot_recover_tree(_root, await _work_branch(project_id))
            if recover.get("recovered_from"):
                # Collected, not overwritten: `recover` is rebound each iteration, so only the last
                # repository's value survived the loop — and uncommitted work committed onto an
                # autopilot branch in one of four repositories was never mentioned at all.
                where = f"{_part_of.get(_root) or os.path.basename(_root)}: " if len(roots) > 1 else ""
                recovered.append(f"{where}{recover['recovered_from']}")
            if not recover.get("ok"):
                _autopilot_tasks.pop(project_id, None)
                where = f" in {os.path.basename(_root)}" if len(roots) > 1 else ""
                # Carry WHAT is uncommitted, and a message to commit it under. "commit or stash them
                # first" is a dead end at the worst moment: a shift was refused over one modified
                # lock file and nothing ran for the next six hours, because the person who could
                # have committed it had gone out. The caller can now offer the commit instead.
                from glyph.improve.uncommitted import describe_uncommitted
                found = await describe_uncommitted(_root, run_command=_run_command)
                return {"ok": False,
                        "error": f"{recover.get('error', 'working tree not clean')}{where}",
                        "uncommitted": ({"part": _part_of.get(_root, ""), "root": _root,
                                         **found} if found["files"] else None)}
        # For a GitHub project, pull latest from origin FIRST so the autopilot never fixes stale code.
        # Once per repository: on a solution each part is its own repo with its own origin.
        gh_repo = await _github_repo_for_project(project_id, root)
        seen_slugs: set = set()
        for _root in roots:
            _repo = await _github_repo_for_project(project_id, _root)
            if not _repo or _repo["slug"] in seen_slugs:
                continue
            seen_slugs.add(_repo["slug"])
            async with _repo_lock(_repo.get("local_path") or _root):
                synced = await _repo_manager().sync(_repo["slug"])
            if not synced.get("ok"):
                _autopilot_tasks.pop(project_id, None)
                return {"ok": False,
                        "error": f"could not sync {_repo['slug']} with GitHub first: {synced.get('error')}"}
        await app.state.db.set_autopilot(project_id, state="running", last_error="", current_id=None)
        _autopilot_logs[project_id] = []                     # fresh feed for this session
        _autopilot_log(project_id, "▶ Autopilot started")
        if gh_repo:
            _autopilot_log(project_id, "🔄 Pulled latest from GitHub — working on fresh code")
        # A crash/restart can leave an in-progress label on an issue nobody is working on any more.
        # Unconditional: it was gated on the FIRST part happening to be a registered repo, so a
        # project whose first part is a plain folder never swept ANY tracker. The function iterates
        # every part's tracker and does nothing when there are none.
        await _reconcile_issue_leases(project_id)
        for _rec in recovered:
            _autopilot_log(project_id, f"🧹 Recovered leftover changes from a previous run "
                           f"({_rec}) and returned to your branch")
        # Tell the user up front HOW fixes will be verified — the #1 confusion is a test-less project.
        from glyph.improve.execute import project_has_tests, has_verification
        preview_url = (await app.state.db.get_project(project_id) or {}).get("preview_url") or ""
        if not project_has_tests(root):
            if has_verification(root, preview_url):
                _autopilot_log(project_id, "ℹ No unit tests — verifying fixes via build/lint"
                               + (" + boot smoke" if preview_url else "") + " instead")
            else:
                _autopilot_log(project_id, "⚠ No tests, build/lint script, or preview URL — fixes "
                               "can't be verified. Add one, then restart.", kind="error")
        _autopilot_tasks[project_id] = asyncio.create_task(_run_autopilot(project_id, root))
    except Exception:
        _autopilot_tasks.pop(project_id, None)
        raise
    return {"ok": True, "state": "running"}


@app.post("/api/projects/{project_id}/improve/autopilot")
async def improve_autopilot(project_id: str, body: AutopilotAction):
    if body.action == "pause":
        task = _autopilot_tasks.get(project_id)
        if task:
            task.cancel()
        await app.state.db.set_autopilot(project_id, state="paused")
        return {"ok": True, "state": "paused"}
    if body.action == "play":
        return await _start_autopilot_shift(project_id)
    return {"ok": False, "error": "unknown action"}


class AutopilotCommit(BaseModel):
    part: str = ""
    message: str
    #: The exact paths the user was shown. Without them the server re-reads the tree at press time
    #: and commits whatever it then finds — a half-finished edit made while the card was on screen,
    #: under a subject naming only the file they approved.
    paths: list[str] = []
    #: The absolute repository root the refusal named. Checked against this project's own roots, so
    #: a card left over from another project cannot commit here — resolving by part name alone
    #: cannot tell the difference, and `""` (a single-repo project's part name) matches anything.
    root: str = ""


@app.post("/api/projects/{project_id}/improve/autopilot/commit")
async def autopilot_commit_uncommitted(project_id: str, body: AutopilotCommit):
    """Commit what is blocking a shift, under a message the user read and approved.

    Deliberately its own call rather than a flag on `play`: this writes to the user's own branch,
    so it happens because they pressed a button that said what it would do — never as a side
    effect of starting the loop. Held under the engine's git lock, like every other write here."""
    from glyph.improve.uncommitted import commit_uncommitted
    roots = {pt.name: pt.root_dir for pt in await _project_repo_parts(project_id)}
    if not roots:
        return {"ok": False, "error": "set a project folder first"}
    if body.root:
        # The refusal carried an unambiguous absolute path. Trust it only after confirming it is
        # one of THIS project's repositories: the card can outlive a switch to another project,
        # and then the part name means a different directory.
        here = {os.path.realpath(r) for r in roots.values()}
        if os.path.realpath(body.root) not in here:
            return {"ok": False, "error": (
                "that folder isn't part of this project any more — reopen the project and press "
                "Start again to see what is actually blocking it")}
        root = body.root
    else:
        root = roots.get(body.part) if body.part else next(iter(roots.values()))
    if not root:
        return {"ok": False,
                "error": f"'{body.part}' does not name a repository of this project"}
    async with _repo_lock(root):
        return await commit_uncommitted(root, body.message, run_command=_run_command,
                                        paths=body.paths or None)


# ---- source control: the bar that is only there when the tree is dirty -----------------------------
#
# Same three verbs an editor's source-control view has, deliberately NOT a panel: uncommitted changes
# are only interesting when there are any, so this surfaces where the person already is and is absent
# the rest of the time. The endpoints are separate from `autopilot/commit` above because that one
# commits AND STARTS THE SHIFT — right where it lives (the person pressed Start and was told what was
# in the way), and the reason there was no way to commit and stop.


class SourceControlAction(BaseModel):
    #: The absolute repository root the bar was drawn from, checked against this project's own
    #: roots below. The bar is on every screen and outlives a sidebar project switch, so a row left
    #: over from another project must not act here — and the part NAME cannot tell the difference,
    #: since a single-repo project's part name is often "".
    root: str = ""
    message: str = ""
    #: The exact paths the person saw. Without them the server re-reads the tree at press time and
    #: commits whatever it then finds, under a subject naming only what they approved.
    paths: list[str] = []
    #: Which set-aside to put back. A token rather than a `stash@{N}`: refs are POSITIONS, and one
    #: `git stash` anywhere between the bar's last poll and the press renumbers every one of them.
    token: str = ""


async def _source_control_root(project_id: str, root: str) -> tuple[str, dict | None]:
    """`root` if it is one of this project's repositories, else an error dict to return as-is."""
    roots = [pt.root_dir for pt in await _project_repo_parts(project_id)]
    if not roots:
        return "", {"ok": False, "error": "set a project folder first"}
    if not root:
        return "", {"ok": False, "error": "no repository was named"}
    if os.path.realpath(root) not in {os.path.realpath(r) for r in roots}:
        return "", {"ok": False, "error": (
            "that folder isn't part of this project any more — reopen the project to see what is "
            "actually in its repositories")}
    return root, None


@app.get("/api/projects/{project_id}/source-control")
async def source_control_status(project_id: str):
    """What each of this project's repositories has waiting: changed files, branch, commits ahead.

    Read-only and deliberately OUTSIDE the git lock. The bar polls, and a fix run can hold that lock
    for minutes — a status poll queued behind it would freeze the bar (and, through the shared
    connection, make the app feel hung) to tell someone something that was already on screen."""
    from glyph.improve import sourcecontrol as sc
    from glyph.improve.deliver import merge_offer
    parts = await _project_repo_parts(project_id)
    work = await _work_branch(project_id)
    repos = []
    for pt in parts:
        row = await sc.describe_repo(pt.root_dir, pt.name, run_command=_run_command)
        # "<branch> has N commits that aren't in <default> yet" + the one button that merges it —
        # or None for no line (default branch, the project's work line, nothing ahead).
        try:
            repo = await _github_repo_for_project(project_id, pt.root_dir)
            row["merge"] = await merge_offer(pt.root_dir, repo, run_command=_run_command,
                                             work_branch=work)
        except Exception:                       # noqa: BLE001 — never costs the rest of the tab
            row["merge"] = None
        repos.append(row)
    return {"ok": True, "repos": repos}


@app.post("/api/projects/{project_id}/source-control/commit")
async def source_control_commit(project_id: str, body: SourceControlAction):
    """Commit what the person read, under the message they read, on the branch they were shown.

    It starts nothing. That is the entire difference from `autopilot/commit`, and the defect this
    endpoint was written to remove."""
    from glyph.improve import sourcecontrol as sc
    root, err = await _source_control_root(project_id, body.root)
    if err:
        return err
    async with _repo_lock(root):
        return await sc.commit_here(root, body.message, body.paths, run_command=_run_command)


@app.get("/api/projects/{project_id}/source-control/diff")
async def source_control_diff(project_id: str, root: str = "", path: str = "", whole: bool = False):
    """One uncommitted file's change, for the Changes tab. Outside the git lock, like the status
    read: it only reads, and a fix run holding the lock for minutes must not freeze the tab."""
    from glyph.improve import sourcecontrol as sc
    root, err = await _source_control_root(project_id, root)
    if err:
        return err
    return await sc.file_diff(root, path, run_command=_run_command, whole=whole)


#: The "Suggest message" model call. Paused while it waits at the video gate (offclock.bounded).
SUGGEST_COMMIT_TIMEOUT_S = 120.0


class SuggestCommitBody(BaseModel):
    root: str = ""
    paths: list[str] = []


@app.post("/api/projects/{project_id}/source-control/suggest")
async def source_control_suggest(project_id: str, body: SuggestCommitBody):
    """A commit message written from the picked files' changes — the tab's "Suggest message"."""
    from glyph.improve import sourcecontrol as sc
    root, err = await _source_control_root(project_id, body.root)
    if err:
        return err
    if not body.paths:
        return {"ok": False, "error": "pick at least one file"}
    from glyph.agent.engine import _set_effort
    llm = build_llm(LLM_SETTINGS.get("utility_model") or LLM_SETTINGS.get("model"))
    _set_effort(llm, "off")
    try:
        async with bounded(SUGGEST_COMMIT_TIMEOUT_S):
            return await sc.suggest_commit_message(root, body.paths, llm, run_command=_run_command)
    except TimeoutError:
        return {"ok": False, "error": "the model took too long — try again, or write the message"}
    except Exception as exc:          # noqa: BLE001 — a failed suggestion is a message, not a 500
        return {"ok": False, "error": f"could not suggest a message: {exc}"}


@app.post("/api/projects/{project_id}/source-control/push")
async def source_control_push(project_id: str, body: SourceControlAction):
    from glyph.improve import sourcecontrol as sc
    root, err = await _source_control_root(project_id, body.root)
    if err:
        return err
    async with _repo_lock(root):
        return await sc.push_repo(root, run_command=_run_command)


@app.post("/api/projects/{project_id}/source-control/publish")
async def source_control_publish(project_id: str, body: SourceControlAction):
    """Put a branch that has never been pushed onto the remote for the first time.

    Its own endpoint rather than a flag on `/push`, because the two refuse in opposite directions:
    `push_repo` refuses WITHOUT an upstream (it will not let `push.autoSetupRemote` invent a remote
    branch behind a one-word button) and `publish_branch` refuses WITH one. A shared handler would
    have to guess which the person meant, from a button they had already chosen between.

    Under the git lock like every other write here. It is also the only action in this file that
    leaves the machine, which is why `_source_control_root` matters more here than anywhere else."""
    from glyph.improve import sourcecontrol as sc
    root, err = await _source_control_root(project_id, body.root)
    if err:
        return err
    async with _repo_lock(root):
        return await sc.publish_branch(root, run_command=_run_command)


@app.post("/api/projects/{project_id}/source-control/set-aside")
async def source_control_set_aside(project_id: str, body: SourceControlAction):
    """Stash the uncommitted changes so the tree goes clean — recoverable, unlike a discard.

    The refusal is passed through in `set_work_aside`'s own words: it is the only thing carrying the
    stash ref, and a stash nobody is told about is a stash nobody recovers."""
    from glyph.improve import sourcecontrol as sc
    root, err = await _source_control_root(project_id, body.root)
    if err:
        return err
    async with _repo_lock(root):
        return await sc.set_work_aside(root, run_command=_run_command)


@app.post("/api/projects/{project_id}/source-control/discard")
async def source_control_discard(project_id: str, body: SourceControlAction):
    """Discard the picked files' changes from the Changes tab — kept in a marked stash the bar lists
    with Put back, so a wrong press costs nothing (`sourcecontrol.discard_files`). Under the git lock:
    it writes to the shared checkout."""
    from glyph.improve import sourcecontrol as sc
    root, err = await _source_control_root(project_id, body.root)
    if err:
        return err
    async with _repo_lock(root):
        return await sc.discard_files(root, body.paths, run_command=_run_command)


@app.post("/api/projects/{project_id}/source-control/put-back")
async def source_control_put_back(project_id: str, body: SourceControlAction):
    """Put back a set-aside the PERSON made, so getting it back is a press rather than a terminal.

    Under the git lock like every other write here: this pops into the shared checkout that a fix
    run, a session and the autopilot are all standing in. `put_back` refuses any entry that is not
    the person's own — a run's bracket is that run's to give back."""
    from glyph.improve import sourcecontrol as sc
    root, err = await _source_control_root(project_id, body.root)
    if err:
        return err
    async with _repo_lock(root):
        return await sc.put_back(root, body.token, run_command=_run_command)


class SourceControlMerge(BaseModel):
    root: str = ""
    #: The branch the row was drawn from. The press is about THAT branch; if the checkout has moved
    #: since, merging whatever is checked out now would merge something nobody was shown.
    branch: str = ""
    #: The branch head the row was drawn from. A commit landing between the poll and the press
    #: (a run is often still working in this checkout) would otherwise be merged unseen.
    sha: str = ""


@app.post("/api/projects/{project_id}/source-control/merge")
async def source_control_merge(project_id: str, body: SourceControlMerge):
    """Merge the repository's current branch into its default branch — the Changes tab's
    "Merge into <default>". On GitHub (a repository Glyph manages): push, open or reuse a PR, merge
    it. Otherwise: fast-forward the default branch's ref, never touching the checkout, and refuse
    when that is not possible (`deliver.merge_locally`). Under the git lock like every write here."""
    from glyph.improve.deliver import merge_offer, merge_locally, merge_on_github
    root, err = await _source_control_root(project_id, body.root)
    if err:
        return err
    async with _repo_lock(root):
        repo = await _github_repo_for_project(project_id, root)
        offer = await merge_offer(root, repo, run_command=_run_command,
                                  work_branch=await _work_branch(project_id))
        if not body.branch or not body.sha:
            return {"ok": False, "error": "no branch was named — reopen the Changes tab and try again"}
        if offer is None:
            return {"ok": False, "error": f"there is nothing on {body.branch} to merge any more"}
        if body.branch != offer["branch"]:
            return {"ok": False, "error": (f"this repository is on {offer['branch']} now, not "
                                           f"{body.branch} — look at the Changes tab again")}
        if body.sha != offer["sha"]:
            return {"ok": False, "error": (f"{body.branch} has new commits since the Changes tab "
                                           f"showed it — look at it again before merging")}
        if not offer["allowed"]:
            return {"ok": False, "error": offer["reason"]}
        if offer["route"] == "local":
            return await merge_locally(root, offer["branch"], offer["default_branch"],
                                       run_command=_run_command)
        return await merge_on_github(_repo_manager(), repo, offer["branch"],
                                     offer["default_branch"])


# ---- the Steward: durable ownership charter + continuous scheduled shifts --------------------------
_STEWARD_CADENCES = {"off", "continuous", "hourly", "every_6h", "daily"}


class StewardConfig(BaseModel):
    enabled: bool | None = None
    cadence: str | None = None
    charter: str | None = None


@app.get("/api/projects/{project_id}/steward")
async def get_project_steward(project_id: str):
    s = await app.state.db.get_steward(project_id)
    s["running"] = project_id in _autopilot_tasks
    return s


@app.put("/api/projects/{project_id}/steward")
async def set_project_steward(project_id: str, body: StewardConfig):
    fields: dict = {}
    if body.cadence is not None:
        fields["cadence"] = body.cadence if body.cadence in _STEWARD_CADENCES else "off"
    if body.charter is not None:
        fields["charter"] = body.charter
    if body.enabled is not None:
        fields["enabled"] = bool(body.enabled)
        if body.enabled:
            fields["next_shift_at"] = time.time()        # first scheduled shift starts on the next tick
    await app.state.db.set_steward(project_id, **fields)
    if body.charter is not None:
        # The project's `goal` IS the charter's one-line summary — the project panel shows it and says
        # "no charter yet" when it's empty. Deriving it only in the post-run hook meant a charter edited
        # or pasted by hand left the panel claiming there was no charter at all.
        from glyph.steward.charter import goal_summary
        await app.state.db.set_project_goal(project_id, goal_summary(body.charter))
    return {"ok": True, "steward": await app.state.db.get_steward(project_id)}


@app.post("/api/projects/{project_id}/steward/charter/recover")
async def recover_project_charter(project_id: str):
    """Rescue a finished charter from the project's charter sessions and save it.

    The interview is expensive — a long conversation the user sat through. If the automatic save ever
    misses it (it has), the work is still there in the session's messages, and redoing the interview to
    recover it is the wrong answer. Scans this project's charter sessions newest-first."""
    from glyph.steward.charter import find_charter, goal_summary
    sessions = [s for s in await app.state.db.list_sessions(project_id) if s.get("kind") == "charter"]
    for s in sorted(sessions, key=lambda x: x.get("created_at") or "", reverse=True):
        charter = find_charter(await app.state.db.get_messages(s["id"]))
        if charter:
            await app.state.db.set_steward(project_id, charter=charter)
            await app.state.db.set_project_goal(project_id, goal_summary(charter))
            return {"ok": True, "session_id": s["id"], "chars": len(charter)}
    return {"ok": False, "error": "no finished charter found in this project's charter sessions"}


@app.post("/api/projects/{project_id}/steward/charter/define")
async def define_project_charter(project_id: str):
    """Open an interactive session where Glyph DEFINES a strong project charter: infer product+audience
    from the code/site, research competitors + SEO + positioning on the web, interview the user for what
    it can't infer, then write a structured charter (saved automatically when finished). Returns the
    session to open and converse with.

    Anchored via `_project_repo_parts` rather than the bespoke `_improve_root` alone, for the same
    reason `_component_state` is: that is the one function every project-level endpoint asks 'what are
    this project's repositories', so this can't drift onto a different answer than the capabilities/
    components endpoints give for the same project. The session's own working_dir only anchors where shell/file
    work happens by default — the engine already tells the agent about EVERY part (its workdir note
    lists every repository, and the injected project map covers all of them, see agent/repo_digest.py),
    so the charter interview already sees the whole solution once the session is allowed to start."""
    import uuid as _uuid
    from glyph.steward.charter import charter_instructions
    parts = await _project_repo_parts(project_id)
    if not parts:
        return {"ok": False, "error": "set a project folder first"}
    root = parts[0].root_dir
    proj = await app.state.db.get_project(project_id) or {}
    preview = (proj.get("preview_url") or "").strip()
    existing = (await app.state.db.get_steward(project_id)).get("charter") or ""
    directive = (
        "Define a strong CHARTER for this project — the durable statement that will steer all autonomous "
        "improvement work, so it must be concrete, not thin.\n\n"
        "Work in this order:\n"
        "1) UNDERSTAND the product from the code: read key files to infer what it is, "
        "who it's for, and the tech.\n"
        + (f"2) LOOK at the running product at {preview} with `browser` (navigate + screenshot + read "
           "the page text) to "
           "see how it presents and what it offers.\n" if preview else
           "2) (No preview URL is set, so infer the product surface from the code + any README/marketing copy.)\n")
        + "3) RESEARCH the web with `search`: find 2-4 real competitors, how they position themselves, and the SEO "
        "topics/keywords this kind of product should own. Note gaps to exploit and differentiation angles "
        "(e.g. a specialisation).\n"
        "4) INTERVIEW the user for what you cannot infer — ask ONE concise question at a time and wait for "
        "the answer: the business model, the ONE north-star metric of success (e.g. demo bookings, "
        "sign-ups, revenue), the ideal customer, the intended differentiation/positioning, and any "
        "competitors they care about.\n"
        "5) SYNTHESISE a charter with these sections: **Product & audience**, **North-star goal & metric**, "
        "**Positioning & differentiation**, **Competitive landscape**, **SEO / discovery**, **Brand & tone**, "
        "**Now-priorities**. Keep each section tight and specific — no filler.\n"
        + (f"\nAn earlier charter exists — refine it, don't ignore it:\n{existing[:1500]}\n" if existing else "")
        + charter_instructions())
    session_id = _uuid.uuid4().hex
    await app.state.db.create_session(session_id, project_id, "Define project charter", kind="charter")
    await app.state.db.set_session_working_dir(session_id, root)
    await app.state.engine.enqueue(session_id, project_id, directive, verify=False)
    return {"ok": True, "session_id": session_id}


async def _autopilot_root(project_id: str) -> tuple[str | None, dict | None]:
    """The repository the improve/autopilot integration branch lives in right NOW.

    `autopilot_diff`/`autopilot_merge` act on that branch, not on any one proposal named in the
    request — but each part of a multi-repo project carries its OWN improve/autopilot branch
    (`dispatch_fix_run` stacks a fix onto the branch inside the proposal's own part), so 'the
    accumulated diff to review' is only well-defined for the repository autopilot actually delivered
    fixes into. Resolved from `current_id` — the proposal autopilot most recently dispatched (see
    `_autopilot_deps.dispatch`) — via the same `_root_for_proposal` every other proposal-scoped action
    uses, so this can't silently diff or merge the wrong checkout.

    A project with no real parts is unaffected: resolution goes straight through `_improve_root`
    exactly as it always has, whether or not autopilot has ever run — there is only one repository the
    branch could possibly be in."""
    if not await app.state.db.list_parts(project_id):
        root = await _improve_root(project_id)
        return (root, None) if root else (None, {"ok": False, "error": "no project directory"})
    from glyph.knowledge.improve import ProposalStore
    proposals = ProposalStore(project_dir(project_id)).load()
    # Where a fix was last DELIVERED, not what was last picked up. `current_id` is written at
    # dispatch and says which item is being worked — which is a different repository as soon as the
    # next item comes from another part, and it may be one that never got an `improve/autopilot`
    # branch at all (its fix failed the gate, or its lane was skipped). Branch diff then showed
    # "(no changes)" and Merge branch reported "no 'improve/autopilot' branch yet", while a verified
    # fix sat on another repository's branch. `delivered_root` was already stamped by `_deliver_one`
    # and read by nothing.
    delivered = [p for p in proposals if (p.source or {}).get("delivered_root")]
    if delivered:
        # By WHEN, not by position: the ledger is not in delivery order, so `[-1]` returned whichever
        # delivered proposal happened to sit last in the file. A fix delivered at 05:00 whose
        # proposal sits near the top was invisible behind one delivered at 02:00 near the bottom —
        # and once that repo's branch was merged, Branch diff read "(no changes)" for good.
        delivered.sort(key=lambda p: str((p.source or {}).get("delivered_at") or ""))
        return str((delivered[-1].source or {})["delivered_root"]), None
    current_id = (await app.state.db.get_autopilot(project_id)).get("current_id")
    if not current_id:
        return None, {"ok": False, "error": "autopilot hasn't worked on anything in this project yet "
                                             "— there's no repository to show"}
    proposal = next((p for p in proposals if p.id == current_id), None)
    if proposal is None:
        return None, {"ok": False, "error": "the last proposal autopilot worked on is gone"}
    return await _root_for_proposal(project_id, proposal)


@app.get("/api/projects/{project_id}/improve/autopilot/diff")
async def autopilot_diff(project_id: str):
    from glyph.improve.merge import autopilot_branch_diff
    root, err = await _autopilot_root(project_id)
    if err:
        return {**err, "diff": ""}
    return {"ok": True, "diff": await autopilot_branch_diff(root, run_command=_run_command)}


@app.post("/api/projects/{project_id}/improve/autopilot/merge")
async def autopilot_merge(project_id: str):
    from glyph.improve.merge import merge_autopilot_branch
    if (await app.state.db.get_autopilot(project_id)).get("state") == "running":
        return {"ok": False, "error": "pause autopilot before merging its branch"}
    root, err = await _autopilot_root(project_id)
    if err:
        return err
    # Same git lock the autopilot + the engine worker use — so this user-triggered merge can't collide
    # with a concurrent session's git ops (checkout/commit) in the shared checkout.
    async with _repo_lock(root):
        return await merge_autopilot_branch(root, run_command=_run_command)


@app.post("/api/projects/{project_id}/improve/autopilot/pr")
async def autopilot_open_pr(project_id: str):
    """Push the autopilot branch to GitHub and open a PR — for GitHub projects the safe
    alternative to a local merge (the human reviews on GitHub)."""
    if (await app.state.db.get_autopilot(project_id)).get("state") == "running":
        return {"ok": False, "error": "pause autopilot before opening a PR"}
    # The repository whose `improve/autopilot` branch this is — the same resolution its two sibling
    # buttons (Branch diff, Merge branch) already use. Each part carries its own such branch, so a
    # first-match lookup opened the PR against a different repository than the diff the user had
    # just read: either it fails for want of the branch, or it proposes a stale unrelated one.
    root, err = await _autopilot_root(project_id)
    if err:
        return err
    repo = await _github_repo_for_project(project_id, root)
    if not repo:
        return {"ok": False, "error": "not a GitHub project — use Merge branch instead"}
    from glyph.improve.merge import AUTOPILOT_BRANCH
    async with _repo_lock(repo.get("local_path") or root):
        res = await _repo_manager().push_and_open_pr(
            repo["slug"], AUTOPILOT_BRANCH,
            base=await _work_branch(project_id) or None,
            title="Autopilot improvements",
            body="Automated fixes from Glyph's improve autopilot. Each commit passed the "
                 "suite, build/typecheck, boot smoke, and scoped-diff gate before landing on this branch.")
    return res


class AutopilotCategories(BaseModel):
    categories: list[str] = []


@app.post("/api/projects/{project_id}/improve/autopilot/categories")
async def set_autopilot_categories(project_id: str, body: AutopilotCategories):
    """Which categories the autopilot runs automatically (empty = all). Takes effect on the next refill/
    pick even mid-run (deps read it fresh each loop)."""
    valid = [c for c in body.categories if c in _AUTOPILOT_ALL]
    await app.state.db.set_autopilot(project_id, categories=valid)
    hub.broadcast({"type": "autopilot", "project_id": project_id,
                   **(await app.state.db.get_autopilot(project_id))})
    return {"ok": True, "categories": valid}


class AutopilotWorkBranch(BaseModel):
    branch: str = ""                  # "" = each repository's own default branch (the old behaviour)
    create: bool = False              # also create it where it is missing, off that repo's default


async def _work_branch(project_id: str) -> str:
    """The branch this project's automated work goes to, or "" for each repository's own default.

    Every PR the improve loop opens has to read this, not just autopilot's ship path: the Open PR
    button, the autopilot branch and an accepted initiative all landed on the default branch while
    the board said the project was working on `beta`.
    """
    try:
        return str((await app.state.db.get_autopilot(project_id)).get("work_branch") or "")
    except Exception:
        return ""


async def _project_parts(project_id: str) -> list[tuple[str, str]]:
    """(name, root) per repository — the project's parts, or its single root when it has none."""
    parts = [(str(x.get("name") or ""), str(x.get("root_dir") or ""))
             for x in await app.state.db.list_parts(project_id)]
    parts = [(n, r) for n, r in parts if r]
    if parts:
        return parts
    root = (await app.state.db.get_project(project_id) or {}).get("root_dir") or ""
    return [("", root)] if root else []


@app.get("/api/projects/{project_id}/improve/autopilot/work-branch")
async def get_autopilot_work_branch(project_id: str):
    from glyph.improve.work_branch import work_branch_status
    line = str((await app.state.db.get_autopilot(project_id)).get("work_branch") or "")
    parts = await _project_parts(project_id)
    return {"ok": True, "branch": line,
            "parts": await work_branch_status(parts, line, run_command=_run_command)}


@app.post("/api/projects/{project_id}/improve/autopilot/work-branch")
async def set_autopilot_work_branch(project_id: str, body: AutopilotWorkBranch):
    """The branch autopilot works on — a release line like `beta`, so a shift's fixes accumulate
    somewhere the user tests before merging to production.

    Fixes are CUT from the line and their PRs TARGET it; nothing else about delivery changes, and
    `autonomy_level` still decides whether a repository may be shipped to at all. Empty clears it,
    and each repository goes back to its own default branch.

    A missing branch is reported, not invented: `create` (the user's click) makes it off that
    repository's default. A release branch is a decision about how a repository ships."""
    from glyph.improve.work_branch import create_work_branch, work_branch_status
    line = (body.branch or "").strip()
    parts = await _project_parts(project_id)
    created: list[str] = []
    problems: list[str] = []
    if line and body.create:
        # Where the PRs will point, not just in the clone. A line that exists only locally is not a
        # base GitHub can accept — it answers "Base ref must be a branch" AFTER the fix branch has
        # been pushed, which is the worst moment to find out. Observed live on four repositories.
        # `project_part` rows exist only for multi-repo solutions, so an ordinary GitHub project has
        # none and `_project_parts` names it "" — looking the slug up by that name found nothing and
        # the push was skipped silently, leaving a local-only line behind a success toast. Fall back
        # to the repository registered for the project itself, resolved by the directory.
        slugs = {str(x.get("name") or ""): str(x.get("repo_slug") or "")
                 for x in await app.state.db.list_parts(project_id)}
        for name, root in parts:
            if not slugs.get(name):
                repo = await _github_repo_for_project(project_id, root)
                if repo:
                    slugs[name] = str(repo.get("slug") or "")
        for name, root in parts:
            res = await create_work_branch(root, line, run_command=_run_command)
            if not res.get("ok"):
                problems.append(f"{name or 'the repository'}: {res.get('error', 'could not create it')}")
                continue
            if res.get("created"):
                created.append(name or "the repository")
            slug = slugs.get(name) or ""
            if not slug:
                continue                      # not a GitHub repo — a local line is all it can have
            pushed = await _repo_manager().push(slug, line)
            if not pushed.get("ok"):
                problems.append(f"{name or slug}: created locally but not pushed — "
                                f"{pushed.get('error', 'push failed')}")
                continue
            # That push went to a URL, not to `origin` (github/manager.py `_push_target` explains
            # why), so git wrote no remote-tracking ref and the status below would have to ask the
            # network every time it is read. Record what the push just sent.
            sha = (await _run_command(["git", "rev-parse", line], root) or "").strip()
            if sha:
                await _run_command(["git", "update-ref", f"refs/remotes/origin/{line}", sha], root)
    await app.state.db.set_autopilot(project_id, work_branch=line)
    hub.broadcast({"type": "autopilot", "project_id": project_id,
                   **(await app.state.db.get_autopilot(project_id))})
    return {"ok": True, "branch": line, "created": created, "problems": problems,
            "parts": await work_branch_status(parts, line, run_command=_run_command)}


class WorkLineRelease(BaseModel):
    # The repositories to release, by part name ("" for a single-repository project). None = every
    # repository with work on the line. The panel names the ones whose line is on GitHub, so one
    # repository that lacks it no longer holds back the ones that have it.
    parts: list[str] | None = None


@app.post("/api/projects/{project_id}/improve/autopilot/work-branch/release")
async def release_work_branch(project_id: str, body: WorkLineRelease | None = None):
    """Bring the working line home: one PR per repository, from the line into its default branch.

    This is the step the line exists for. Everything else about the feature — cutting fixes from it,
    targeting it, counting how far ahead it is — only makes sense if the work can eventually reach
    production in one reviewed piece, and nothing offered that: the user was left to merge four
    repositories by hand, which is the "release line nobody merges back" the counter warns about.
    Warning about a dead end is not the same as opening the door.

    A PR, never an automatic merge. This is the one moment the change reaches production, and it is
    the human's to approve — the same reason ship mode's own merges are gated on a repository being
    opted in. Repositories with nothing on the line are skipped rather than opened empty, and one
    that refuses the push is named rather than swallowed."""
    from glyph.improve.work_branch import work_branch_status
    line = await _work_branch(project_id)
    if not line:
        return {"ok": False, "error": "this project has no working line to release"}
    parts = await _project_parts(project_id)
    rows = await work_branch_status(parts, line, run_command=_run_command)
    slugs = {str(x.get("name") or ""): str(x.get("repo_slug") or "")
             for x in await app.state.db.list_parts(project_id)}
    opened, problems, skipped = [], [], []
    only = None if body is None or body.parts is None else set(body.parts)
    for row in rows:
        name, root = row["part"], row["root"]
        if not row["exists"] or row["ahead"] <= 0 or (only is not None and name not in only):
            skipped.append(name or "the repository")
            continue
        slug = slugs.get(name) or ""
        if not slug:
            repo = await _github_repo_for_project(project_id, root)
            slug = str((repo or {}).get("slug") or "")
        if not slug:
            problems.append(f"{name or 'the repository'}: no GitHub repository registered")
            continue
        res = await _repo_manager().push_and_open_pr(
            slug, line, base=row["default_branch"],
            title=f"Release {line} → {row['default_branch']}",
            body=(f"{row['ahead']} commit(s) that Glyph's improve loop landed on `{line}` and that "
                  f"`{row['default_branch']}` does not have yet.\n\nEach one passed the loop's gate "
                  f"before it reached the line. This PR is the step where they reach the default "
                  f"branch, so review it as a release rather than as a single fix."))
        if res.get("ok"):
            opened.append({"part": name, "url": res.get("pr_url") or res.get("url") or "",
                           "ahead": row["ahead"]})
        else:
            problems.append(f"{name or slug}: {res.get('error', 'could not open the PR')}")
    note = ("nothing to release — the line carries no commits the default branch does not have"
            if not opened and not problems else "")
    return {"ok": not problems, "opened": opened, "problems": problems,
            "skipped": skipped, "note": note}


class AutopilotDelivery(BaseModel):
    delivery: str = "branch"          # branch | ship


@app.post("/api/projects/{project_id}/improve/autopilot/delivery")
async def set_autopilot_delivery(project_id: str, body: AutopilotDelivery):
    """How a passed fix is delivered: stacked on `improve/autopilot` for a human to merge (default),
    or shipped — its PR opened and merged, per fix.

    Read fresh on every delivery, so switching mid-shift takes effect on the next item. Turning it on
    is not by itself permission to push: each repository's own `autonomy_level` must be `auto`, which
    is the same dial that governs every other outward action Glyph takes. A repository that has not
    been opted in falls back to branch delivery and says so in the feed."""
    delivery = body.delivery if body.delivery in ("branch", "ship") else "branch"
    await app.state.db.set_autopilot(project_id, delivery=delivery)
    hub.broadcast({"type": "autopilot", "project_id": project_id,
                   **(await app.state.db.get_autopilot(project_id))})
    # Say which repositories this can actually act on, so "ship" never looks armed when it isn't.
    from glyph.improve.ship import may_ship
    blocked: list[str] = []
    if delivery == "ship":
        for part in await _project_repo_parts(project_id):
            repo = await _github_repo_for_project(project_id, part.root_dir)
            allowed, why = may_ship(repo)
            if not allowed:
                blocked.append(f"{part.name or 'this project'}: {why}")
    return {"ok": True, "delivery": delivery, "blocked": blocked}


class DismissBody(BaseModel):
    #: Why, in the person's words — optional, one line. Kept on the proposal so a model that would
    #: propose the same idea again is told what it has to answer (improve/rejections.py).
    reason: str = ""


#: One line, not an essay: the reason is quoted back into a tool result.
_DISMISS_REASON_MAX = 500


@app.post("/api/projects/{project_id}/improve/proposals/{proposal_id}/dismiss")
async def dismiss_proposal(project_id: str, proposal_id: str, body: DismissBody | None = None):
    from glyph.knowledge.improve import ProposalStore
    _record_outcome(project_id, proposal_id, accepted=False)   # the human rejected it — learn from it
    reason = " ".join(((body.reason if body else "") or "").split())[:_DISMISS_REASON_MAX]
    ProposalStore(project_dir(project_id)).update(proposal_id, status="dismissed",
                                                  dismissed_reason=reason)
    return {"ok": True}


@app.post("/api/projects/{project_id}/improve/proposals/{proposal_id}/defer")
async def defer_proposal(project_id: str, proposal_id: str):
    """"Not now": set an item awaiting the person's decision aside — kept, not dismissed, and not
    counted against the cap on what waits for them (improve/attention.py). It is the same status
    the cap uses when a stronger idea takes an item's place; `requeue` brings it back."""
    from glyph.improve.attention import DEFERRED
    from glyph.knowledge.improve import ProposalStore
    store = ProposalStore(project_dir(project_id))
    p = next((x for x in store.load() if x.id == proposal_id), None)
    if p is None:
        return {"ok": False, "error": "no such proposal"}
    if p.status != "proposed":
        return {"ok": False, "error": (
            f"only an item waiting for your decision can be set aside — this one is '{p.status}'")}
    # Who set it aside — the person here, the cap in attention.admit — kept apart so a later refill
    # can bring back what the cap displaced without undoing a person's "not now".
    store.update(proposal_id, status=DEFERRED, source={"deferred_by": "person"})
    hub.broadcast({"type": "improve", "project_id": project_id})
    return {"ok": True, "status": DEFERRED}


@app.patch("/api/projects/{project_id}/improve/config")
async def set_improve_config(project_id: str, body: ImproveConfigPatch):
    if body.level not in ("manual", "propose", "auto"):
        return {"ok": False, "error": "invalid level"}
    await app.state.db.set_improve_autonomy(project_id, body.category, body.level)
    return {"ok": True}


from glyph.improve.dispatch import dispatch_fix_run  # noqa: E402  (module-level so it is monkeypatchable)
from glyph.improve.dispatch import dispatch_review_run  # noqa: E402  (module-level so it is monkeypatchable)
from glyph.improve.dispatch import dispatch_explore_run  # noqa: E402  (module-level so it is monkeypatchable)
from glyph.improve.dispatch import dispatch_plan_run  # noqa: E402  (module-level so it is monkeypatchable)


@app.post("/api/projects/{project_id}/improve/proposals/{proposal_id}/fix")
async def fix_proposal(project_id: str, proposal_id: str):
    return await dispatch_fix_run(app.state.db, app.state.engine, project_id, proposal_id,
                                  run_command=_run_command)


@app.post("/api/projects/{project_id}/improve/proposals/{proposal_id}/plan")
async def plan_proposal(project_id: str, proposal_id: str):
    """Plan an approved finding too large for one pull request: a new session whose first task is
    the finding, run with the plan-task skill — it writes a task tree and builds nothing. Pressing
    it again returns the plan already made."""
    res = await dispatch_plan_run(app.state.db, app.state.engine, project_id, proposal_id)
    if res.get("ok"):
        hub.broadcast({"type": "improve", "project_id": project_id})
    return res


@app.post("/api/projects/{project_id}/improve/proposals/{proposal_id}/review")
async def review_proposal(project_id: str, proposal_id: str):
    """Independently review a delivered fix — read-only, reports findings, changes nothing."""
    return await dispatch_review_run(app.state.db, app.state.engine, project_id, proposal_id,
                                     run_command=_run_command)


@app.post("/api/projects/{project_id}/improve/proposals/{proposal_id}/explore")
async def explore_proposal(project_id: str, proposal_id: str):
    """Investigate a proposal before committing to fixing it — read-only, reports back whether the
    premise holds, what it would touch, and how you'd know it worked."""
    return await dispatch_explore_run(app.state.db, app.state.engine, project_id, proposal_id,
                                      run_command=_run_command)


@app.post("/api/projects/{project_id}/improve/proposals/{proposal_id}/fix-findings")
async def fix_review_findings(project_id: str, proposal_id: str):
    """Send a review's findings back into a fix run. A human pressing this is a deliberate new
    attempt, so `dispatch_fix_run` refreshes the attempt budget for it — the same rule as Retry."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.review_findings import format_findings

    store = ProposalStore(project_dir(project_id))
    proposal = next((p for p in store.load() if p.id == proposal_id), None)
    if proposal is None:
        return {"ok": False, "error": "no such proposal"}
    findings = ((proposal.source or {}).get("review") or {}).get("findings") or []
    if not findings:
        return {"ok": False, "error": "this review found nothing to fix"}
    # A delivered proposal carries `last_gate` from its PASSING gate — that's kept as evidence of
    # what verified the fix (finalize.py), not just as a rejection record. But `dispatch_fix_run`
    # unconditionally turns ANY `last_gate` it finds into `repair_feedback` (the Retry route-back),
    # which would stomp the reviewer's findings we are about to write with a stale, self-contradictory
    # "REJECTED: all checks passed". Drop it in the same write so dispatch never sees it — `drop` is
    # exactly the mechanism `ProposalStore.update` documents for a key that must not be replayed.
    # The review is CONSUMED in the same write. Left in place it outlives the code it describes:
    # `finalize_fix`'s passing path carries `source` forward verbatim, so the board would keep
    # listing findings against a change that has since moved and keep offering "Fix findings",
    # inviting a re-fix of what was just fixed. The card falls back to its ordinary in-progress
    # state ("Fixing…"), which is what is actually true while the repair run is going.
    last_gate = (proposal.source or {}).get("last_gate")
    review = (proposal.source or {}).get("review")
    store.update(proposal_id, source={"repair_feedback":
                                      "A reviewer read this change and found:\n"
                                      + format_findings(findings)},
                drop=("last_gate", "review"))
    result = await dispatch_fix_run(app.state.db, app.state.engine, project_id, proposal_id,
                                    run_command=_run_command)
    if not result.get("ok"):
        # The dispatch refused (dirty tree, no verification, already running, ...) before it ever
        # reached the point where it would have restored `last_gate` itself. Put it back — a delivered
        # proposal silently losing its gate evidence would show up wrong on the board and, if this
        # fix later lands, would be missing from the GitHub issue it gets posted to. The findings go
        # back for the same reason and a stronger one: nothing consumed them, and they are only
        # recoverable by running the whole review again.
        restore = {k: v for k, v in (("last_gate", last_gate), ("review", review)) if v is not None}
        if restore:
            store.update(proposal_id, source=restore)
    return result


#: What a card may be handed back to the queue FROM. `failed` and `needs_manual` are verdicts a
#: human is entitled to overrule. `in_progress` is a claim and `pr_open` a published artifact, so
#: both are checked against the thing they name rather than taken at their word. `delivered` is
#: gate-passed work on a branch nobody has published — redoing it is the user's call, and dispatch
#: resets the fix branch on its own once the card is no longer delivered.
#:
#: Twice now this set was drawn around a STATUS and had to be redrawn around the artifact the status
#: refers to. `merged` stays out: that work is in someone's history.
#: `deferred` is here because "not now" is not "never": an item set aside — by the person, or by the
#: cap on what waits for them (improve/attention.py) — comes back the same way.
_REQUEUABLE = {"failed", "needs_manual", "in_progress", "pr_open", "delivered", "deferred"}


@app.post("/api/projects/{project_id}/improve/proposals/{proposal_id}/requeue")
async def requeue_proposal(project_id: str, proposal_id: str):
    """Put a card back in the queue so the NEXT autopilot shift takes it — without running it now.

    Retry runs the fix immediately, in the foreground, and a shift started while it runs skips that
    repository until it finishes. After closing Glyph mid-shift that is the wrong shape of action:
    the items were never judged, and what the user wants is for the loop to pick them up again when
    it starts. This is that, and it is the only way back into `proposed` — deliberately not a
    general status editor, because status is derived from branches, sessions and issue leases.

    A `last_gate` is kept, not cleared: the next dispatch turns it into `repair_feedback`, so a
    requeued fix starts from what went wrong last time rather than repeating it. The attempt budget
    refreshes on its own — `dispatch_fix_run` gives any non-self-repair run the whole budget."""
    from datetime import datetime, timezone
    from glyph.improve.dispatch import _lease_is_live
    from glyph.knowledge.improve import ProposalStore

    store = ProposalStore(project_dir(project_id))
    proposals = store.load()
    p = next((x for x in proposals if x.id == proposal_id), None)
    if p is None:
        return {"ok": False, "error": "no such proposal"}
    if p.status not in _REQUEUABLE:
        return {"ok": False, "error": (
            f"'{p.status}' work is already somewhere — a branch, a PR or a merge. Dismiss it or "
            f"open its diff instead of putting it back in the queue.")}
    src = dict(p.source or {})
    gone: tuple[str, ...] = ()
    if src.get("pr_url"):
        # Asked of the ARTIFACT, not the status: a card carrying a PR is asked about its PR whatever
        # its status says. `pr_open` records what was true when the PR was opened. Closing a conflicting PR is the
        # ordinary way out of a dependency fix that was cut before its neighbour landed on the line,
        # and refusing on the status alone left that card with nothing to press but Dismiss. Ask the
        # PR. A state we cannot read is not permission: requeueing behind a live PR would leave one
        # open that nothing points at.
        from glyph.improve.pr import pr_number_from_url
        number = pr_number_from_url(str(src.get("pr_url") or ""))
        if not number:
            return {"ok": False, "error": "this card has no PR number to check"}
        repo_root, err = await _root_for_proposal(project_id, p)
        repo = None if err else await _github_repo_for_project(project_id, repo_root)
        if not repo:
            return {"ok": False, "error": "could not work out which repository this PR belongs to"}
        state = await _repo_manager().pr_state(repo["slug"], number)
        if not state.get("ok"):
            return {"ok": False, "error": f"could not check PR #{number}: {state.get('error', '')}"}
        if state.get("merged"):
            return {"ok": False, "error": f"PR #{number} was merged — there is nothing to redo"}
        if state.get("state") == "OPEN":
            return {"ok": False, "error": (
                f"PR #{number} is still open — close it (or merge it) first, then put this back "
                f"in the queue")}
        gone = ("pr_url",)      # the PR is gone; a requeued fix opens its own
    if p.status == "in_progress":
        if await _lease_is_live(app.state.db, p):
            return {"ok": False, "error": "this fix is still running — pause it before releasing it"}
        # Same reasoning as the startup recovery: nothing judged it, so the record of what happened
        # is a marker, not a status that would also hide it from the loop.
        src["interrupted"] = True
        src["interrupted_at"] = datetime.now(timezone.utc).isoformat()
    # `source` is MERGED by update, so a key that must disappear goes through `drop`.
    store.update(proposal_id, status="proposed", source=src,
                 drop=("manual_reason", "deferred_by", *gone))
    hub.broadcast({"type": "improve", "project_id": project_id})
    return {"ok": True, "status": "proposed"}


@app.post("/api/projects/{project_id}/improve/proposals/{proposal_id}/takeover")
async def takeover_proposal(project_id: str, proposal_id: str):
    """Open a normal chat session to take a gate-rejected fix over by hand — no automated gate, the human
    drives. Seeds the agent with the proposal, what was tried, and exactly why the gate rejected it."""
    from glyph.knowledge.improve import ProposalStore
    import uuid as _uuid
    store = ProposalStore(project_dir(project_id))
    proposals = store.load()
    p = next((x for x in proposals if x.id == proposal_id), None)
    if p is None:
        return {"ok": False, "error": "no such proposal"}
    root, err = await _root_for_proposal(project_id, p)
    if err:
        return err
    src = p.source or {}
    gate = src.get("last_gate") or {}
    failed = ", ".join(k for k, v in (gate.get("checks") or {}).items() if not v) or "the gate"
    lines = [f"Take over this improvement by hand — the automated fix was rejected and I'll decide how to "
             f"proceed. Do NOT rush a change; investigate first and propose an approach.",
             f"\nProposal: {p.title} ({p.category}, {p.area or 'repo-wide'})",
             f"What it should do: {p.rationale} — {p.planned_change}"]
    if gate:
        lines.append(f"\nThe automated attempt FAILED {failed}. Gate reason: {gate.get('reason', '')}")
        for name, out in (gate.get("failures") or {}).items():
            lines.append(f"\n[{name}] output:\n{(out or '')[:1200]}")
    if src.get("fix_branch"):
        lines.append(f"\nThe rejected attempt is on branch '{src['fix_branch']}' — inspect it with "
                     f"`git diff {src.get('base_ref', 'HEAD')} {src['fix_branch']}` (don't switch branches "
                     f"while autopilot may be running). Keep the full test suite green.")
    session_id = _uuid.uuid4().hex
    await app.state.db.create_session(session_id, project_id, f"Take over: {p.title}"[:80],
                                      proposal_id=proposal_id)
    await app.state.db.set_session_working_dir(session_id, root)
    p.source = {**src, "fix_session_id": session_id}         # newest session for the 'Open session' link
    store.save(proposals)
    await app.state.engine.enqueue(session_id, project_id, "\n".join(lines), verify=False)
    return {"ok": True, "session_id": session_id}


_AUTO_CAP = 10   # max fix runs auto-dispatched per scan / per Fix-all (blast-radius bound)


class FixAll(BaseModel):
    categories: list[str]


@app.get("/api/projects/{project_id}/improve/proposals/{proposal_id}/diff")
async def proposal_diff(project_id: str, proposal_id: str):
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.merge import diff_fix
    p = next((x for x in ProposalStore(project_dir(project_id)).load() if x.id == proposal_id), None)
    if p is None:
        return {"ok": False, "error": "no such proposal"}
    root, err = await _root_for_proposal(project_id, p)
    if err:
        return err
    return {"ok": True, "diff": await diff_fix(root, p.to_dict(), run_command=_run_command)}


@app.post("/api/projects/{project_id}/improve/proposals/{proposal_id}/merge")
async def merge_proposal(project_id: str, proposal_id: str):
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.merge import merge_fix
    store = ProposalStore(project_dir(project_id))
    loaded = store.load()
    # a merge mutates the shared working tree — never do it while a queued/running fix is using it.
    if any(x.status == "in_progress" for x in loaded):
        return {"ok": False, "status": None,
                "error": "a fix is still running — wait for it to finish before merging"}
    p = next((x for x in loaded if x.id == proposal_id), None)
    if p is None:
        return {"ok": False, "error": "no such proposal"}
    root, err = await _root_for_proposal(project_id, p)
    if err:
        return err
    # Under the engine's git lock, like every other shared-checkout git operation here (autopilot
    # delivery, accepting an initiative). The `in_progress` check above only knows
    # about improve's own fixes; a github or chat run standing in the same tree was previously
    # caught, crudely, by `merge_fix`'s dirty-tree refusal — and now that the merge SETS the tree
    # aside instead of refusing, it would take that run's half-written files with it.
    async with _repo_lock(root):
        res = await merge_fix(root, p.to_dict(), run_command=_run_command)
    if res["ok"]:
        store.set_status(proposal_id, "merged")
        _record_outcome(project_id, proposal_id, accepted=True)   # merged → the human accepted it
        # Close the loop on the tracker. A PR gets this free via "Closes #N", but a local merge never
        # touches GitHub — so the issue would sit open forever describing work that's already shipped.
        await _close_work_issue(project_id, proposal_id)
    # `error` is not only for a failed merge. A merge can succeed and still fail to give the user
    # their uncommitted work back (a genuine overlap with the fix), and `None if res["ok"]` dropped
    # exactly that on the floor — the one outcome the person has to be told about, since a kept
    # stash nobody names is a stash nobody recovers. `ok` stays True: it really did merge.
    return {"ok": res["ok"], "status": "merged" if res["ok"] else p.status,
            "error": res.get("set_aside_error") if res["ok"] else res["reason"],
            **({"set_aside_kept": res["set_aside_kept"]} if res.get("set_aside_kept") else {})}


@app.post("/api/projects/{project_id}/improve/fix-all")
async def fix_all(project_id: str, body: FixAll):
    from glyph.knowledge.improve import ProposalStore
    config = await app.state.db.get_improve_config(project_id)
    cats = set(body.categories)
    dispatched = 0
    for p in ProposalStore(project_dir(project_id)).load():
        if dispatched >= _AUTO_CAP:
            break
        if p.status == "proposed" and p.category in cats and config.get(p.category, "propose") != "manual":
            r = await dispatch_fix_run(app.state.db, app.state.engine, project_id, p.id, run_command=_run_command)
            if r.get("ok"):
                dispatched += 1
    return {"ok": True, "dispatched": dispatched}


@app.post("/api/projects/{project_id}/improve/proposals/{proposal_id}/pr")
async def open_proposal_pr(project_id: str, proposal_id: str):
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.pr import open_fix_pr
    store = ProposalStore(project_dir(project_id))
    loaded = store.load()
    if any(x.status == "in_progress" for x in loaded):     # PR delivery touches the shared tree too
        return {"ok": False, "error": "a fix is still running — wait for it to finish"}
    p = next((x for x in loaded if x.id == proposal_id), None)
    if p is None:
        return {"ok": False, "error": "no such proposal"}
    # the fix branch lives in the working dir the fix actually ran in — the proposal's part when it
    # has one; push/PR run in the repo's clone. They must be the same tree, or the fix branch won't
    # exist where `gh` runs. Fail loudly rather than opaquely.
    root, err = await _root_for_proposal(project_id, p)
    if err:
        return err
    # Resolved by DIRECTORY, not by project: a multi-repo project links one row per part, and the
    # first match is whichever the database listed. The check below is about the tree holding the
    # fix branch, so it has to be that tree's repository.
    repo = await _github_repo_for_project(project_id, root)
    if not repo:
        return {"ok": False, "error": "this project is not a github repo"}
    if root != repo.get("local_path"):
        return {"ok": False, "error": "the project's working directory is not the managed github clone"}
    # Under the git lock, for the reason `merge_proposal` spells out: this checks out the fix branch
    # in the shared clone and now sets aside whatever is in the tree, which must not be another
    # run's work-in-progress.
    async with _repo_lock(root):
        res = await open_fix_pr(_repo_manager(), repo, p.to_dict(), run_command=_run_command,
                                base_branch=await _work_branch(project_id))
    if res.get("ok"):
        p.source = {**(p.source or {}), "pr_url": res.get("pr_url")}
        p.status = "pr_open"
        store.save(loaded)
        _record_outcome(project_id, proposal_id, accepted=True)   # opened a PR → the human accepted it
    return res


class MergePr(BaseModel):
    strategy: str = "squash"


@app.post("/api/projects/{project_id}/improve/proposals/{proposal_id}/merge-pr")
async def merge_proposal_pr(project_id: str, proposal_id: str, body: MergePr):
    """Merge the PR this proposal opened, without leaving Glyph.

    Not gated on GitHub Actions: the improvement-loop gate already ran the suite and the build against
    this exact commit, locally, and local verification is the standard here (see RepoManager.merge_pr).
    """
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.pr import pr_number_from_url
    store = ProposalStore(project_dir(project_id))
    proposals = store.load()
    p = next((x for x in proposals if x.id == proposal_id), None)
    if p is None:
        return {"ok": False, "error": "no such proposal"}
    if p.status != "pr_open":
        return {"ok": False, "error": "this proposal has no open PR to merge"}
    # The proposal's OWN repository. `gh pr merge <n>` takes only a number and resolves the
    # repository from the clone it runs in, so a first-match lookup here does not fail — it merges
    # whatever PR happens to carry that number in another part, squashes it to that repo's default
    # branch and deletes its branch, while this proposal is recorded as merged. Every other
    # proposal-scoped action resolves the root first; this one did not.
    root, err = await _root_for_proposal(project_id, p)
    if err:
        return err
    repo = await _github_repo_for_project(project_id, root)
    if not repo:
        return {"ok": False, "error": "this project is not a GitHub repo"}
    number = pr_number_from_url((p.source or {}).get("pr_url", ""))
    if number is None:
        return {"ok": False, "error": "no PR number recorded for this proposal"}
    mgr = _repo_manager()
    res = await mgr.merge_pr(repo["slug"], number, strategy=body.strategy)
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error", "merge failed")}
    store.set_status(proposal_id, "merged")
    _record_outcome(project_id, proposal_id, accepted=True)     # merged → the human accepted it
    # The merge happened on GitHub, so this clone is now behind — and the NEXT fix branches from it.
    # Refresh it, but never call a landed merge a failure because the refresh didn't take.
    synced = False
    try:
        synced = bool((await mgr.sync(repo["slug"])).get("ok"))
    except Exception:
        synced = False
    return {"ok": True, "status": "merged", "number": number, "synced": synced}


@app.post("/api/projects/{project_id}/improve/proposals/{proposal_id}/issue")
async def file_proposal_as_issue(project_id: str, proposal_id: str):
    """File a curated finding as a GitHub issue (human-initiated, so it writes directly). Dedups against
    the repo's open issues and links proposal↔issue via source.issue_number/issue_url."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.issues import (format_issue, find_duplicate_issue, issue_labels, LABEL_COLOURS)
    store = ProposalStore(project_dir(project_id))
    proposals = store.load()
    p = next((x for x in proposals if x.id == proposal_id), None)
    if p is None:
        return {"ok": False, "error": "no such proposal"}
    # The tracker of the repository this finding is IN. Filed on a sibling's tracker it reaches the
    # wrong backlog, dedups against the wrong open issues, builds its permalink against a repo that
    # does not contain the file, and stores an issue number that means something else to the
    # `_report_on_issue`/`_close_work_issue` paths, which resolve the repository correctly.
    root, err = await _root_for_proposal(project_id, p)
    if err:
        return err
    repo = await _github_repo_for_project(project_id, root)
    if not repo:
        return {"ok": False, "error": "this project is not a GitHub repo"}
    src = p.source or {}
    if src.get("issue_number"):                          # idempotent — already filed
        return {"ok": True, "issue_url": src.get("issue_url"), "issue_number": src["issue_number"],
                "already": True}

    mgr, slug = _repo_manager(), repo["slug"]
    if p.category in _NEVER_PUBLIC and (await mgr.is_public(slug)) is not False:
        return {"ok": False, "error": f"a {p.category} finding shouldn't be filed on a public tracker — "
                                      f"it would disclose the weakness before a fix exists. Use a "
                                      f"private security advisory instead."}
    def _link(number, url):
        for x in proposals:
            if x.id == proposal_id:
                x.source = {**(x.source or {}), "issue_number": number, "issue_url": url}
        store.save(proposals)

    listing = await mgr.list_issues(slug, "open")
    dup = find_duplicate_issue(p.title, listing.get("issues", []) if listing.get("ok") else [])
    if dup:
        url = dup.get("url") or f"{repo['url'].rstrip('/')}/issues/{dup['number']}"
        _link(dup["number"], url)
        return {"ok": True, "issue_url": url, "issue_number": dup["number"], "deduped": True}

    title, body = format_issue(p.to_dict(), repo_url=repo.get("url") or "",
                               ref=(await _work_branch(project_id)
                                    or repo.get("default_branch") or ""))
    labels = issue_labels(p.to_dict())
    for lbl in labels:
        colour, desc = LABEL_COLOURS.get(lbl, ("ededed", ""))
        await mgr.ensure_label(slug, lbl, colour, desc)
    res = await mgr.create_issue(slug, title, body, labels=labels)
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error", "could not create the issue")}
    url = res.get("issue_url", "")
    number = _issue_number_from_url(url)
    _link(number, url)
    return {"ok": True, "issue_url": url, "issue_number": number}


def _issue_number_from_url(url: str) -> int | None:
    try:
        return int((url or "").rstrip("/").rsplit("/", 1)[-1])
    except (ValueError, AttributeError):
        return None


_SUBJECTIVE_CATS = {"ui", "ux", "design", "improvement"}


class ImproveReview(BaseModel):
    area: str = ""
    categories: list[str]


#: Wider than `_CODE_EXT`/`_SRC_SKIP` above (those only need to spot a top-level source FOLDER):
#: `_read_area_code` reads the actual file contents an LLM reviewer critiques, so it also needs the
#: languages that folder-detection doesn't, e.g. Glyph's own Godot integration (.gd/.tscn).
_REVIEW_CODE_EXT = {".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".java", ".rb", ".php",
                    ".c", ".cpp", ".h", ".hpp", ".cs", ".swift", ".kt", ".vue", ".svelte", ".sql",
                    ".gd", ".tscn"}
_REVIEW_SKIP = {"node_modules", ".git", "dist", "build", ".venv", "venv", "__pycache__", ".next",
                "target", "vendor", ".turbo", "coverage", ".cache", ".idea", ".vscode", "docs"}


def _read_area_code(root: str, area: str) -> str:
    """Read the code the LLM reviewer critiques: the file itself, or (for a dir area) its code files.
    CONFINED to the project root — an `area` from the request body must never escape it (no absolute
    paths, no `../`), mirroring Glyph's files/shell working-dir confinement."""
    from pathlib import Path
    base = Path(root).resolve()
    try:
        p = (base / area).resolve() if area else base
    except OSError:
        return ""
    if not (p == base or base in p.parents):        # refuse to read outside the project root
        return ""
    if p.is_file():
        try:
            return p.read_text(encoding="utf-8", errors="replace")[:12000]
        except OSError:
            return ""
    parts, total, seen = [], 0, 0
    if p.is_dir():
        for f in sorted(p.rglob("*")):
            if total > 12000 or seen > 400:
                break
            rel = f.relative_to(base)
            if any(part in _REVIEW_SKIP for part in rel.parts):   # skip node_modules/.git/.venv/… noise
                continue
            if f.is_file() and f.suffix in _REVIEW_CODE_EXT:
                seen += 1
                try:
                    t = f.read_text(encoding="utf-8", errors="replace")[:4000]
                except OSError:
                    continue
                parts.append(f"# {rel.as_posix()}\n{t}")
                total += len(t)
    return "\n\n".join(parts)[:12000]


def _improve_result_line(proposals) -> str:
    if not proposals:
        return "   → no suggestions"
    titles = "; ".join(p.title for p in proposals[:3])
    more = f" (+{len(proposals) - 3} more)" if len(proposals) > 3 else ""
    return f"   → {len(proposals)} suggestion(s): {titles}{more}"


@app.post("/api/projects/{project_id}/improve/review")
async def improve_review(project_id: str, body: ImproveReview):
    return await _improve_review_core(project_id, body.area, body.categories)


async def _improve_review_core(project_id: str, area_label: str, categories, *, checked: bool = False,
                               person_asked: bool = False) -> dict:
    """A model's review of one area. `checked`: through the second check and the attention cap
    (`_write_model_findings`) — how a run reaches it; the button's own path writes as it always did."""
    from glyph.knowledge.improve import ProposalStore, novel_for_area
    from glyph.improve.review import make_reviewer
    # Resolved from the AREA, which on a multi-repo project names its own repository. Reading it
    # against the project's single root looked one repository up inside another.
    root, area, err = await _area_root(project_id, area_label)
    if err:
        return err
    cats = {c for c in categories if c in _SUBJECTIVE_CATS}
    if not cats:
        return {"ok": False, "error": "no subjective categories selected"}
    code = _read_area_code(root, area)
    _autopilot_log(project_id, f"👀 Reviewing {area_label or 'the project'} for {', '.join(sorted(cats))}…")
    util = LLM_SETTINGS.get("utility_model") or LLM_SETTINGS.get("model")
    review = make_reviewer(build_llm(util))
    proposals = await review(area_label, code, list(cats))
    full, info = await _write_model_findings(
        project_id, proposals, checked=checked, person_asked=person_asked,
        direct=lambda: ProposalStore(project_dir(project_id)).replace_area(area_label, cats, proposals,
                                                                           visual=False),
        clear=lambda st: st.clear_area(area_label, cats, visual=False),
        novel=lambda kept, fresh: novel_for_area(kept, area_label, fresh))
    _autopilot_log(project_id, _improve_result_line(proposals), kind="success")
    return {"ok": True, "reviewed": len(proposals), **info,
            "proposals": [_board_row(p) for p in full if p.status != "dismissed"]}


async def _surface_for(project_id: str, name: str = "") -> tuple["Surface | None", str]:
    """The surface to run a capability (design-review/audit/uxwalk/usertest) against, plus WHY not
    when there is none. An unnamed request takes the first surface — the configured list when one
    exists, else the single legacy surface `resolve` derives from `preview_url`, which is what keeps
    a project that never configured any surfaces working exactly as it always has. A NAMED request
    that does not exist returns None rather than the first one: silently testing the wrong surface is
    worse than refusing to test. The two None cases are told apart, because they send the operator to
    completely different places: nothing configured at all (go set one up) vs. a name that doesn't
    match what IS configured (a likely typo — go look at what's actually there)."""
    from glyph.knowledge.surfaces import resolve
    proj = await app.state.db.get_project(project_id) or {}
    found = resolve(proj.get("surfaces") or "", proj.get("preview_url") or "")
    if not found:
        return None, ("this project's app is not running — start it in the project's Dev env tab "
                      "(Glyph reads its address from the dev server's own output)")
    if not name:
        return found[0], ""
    match = next((s for s in found if s.name == name), None)
    if match is None:
        known = ", ".join(s.name for s in found)
        return None, f"no surface named {name!r} — this project has: {known}"
    return match, ""


class ImproveDesignReview(BaseModel):
    area: str = ""
    categories: list[str] = []
    surface_name: str = ""


class SignInRefused(Exception):
    """A surface names an account, and signing in as it did not succeed.

    This is NOT best-effort. Every other browser step here degrades — a failed viewport, an
    unreachable route — because what it produces is additive. A failed sign-in is subtractive: the
    capability goes on to audit the LOGIN PAGE and then persists that through `replace_health` /
    `replace_area`, which REPLACE the previous findings. So the run is refused instead, the way an
    unknown surface name is, and the ledger is left exactly as it was.

    `reason` comes from the browser tool's own result, which is redacted before it is returned (see
    `BrowserTool.run`), and the tool's sign-in errors name the account and the page — never the
    username, never the password."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


async def _sign_in_before(tool, account: str) -> dict:
    """Sign `tool` in as the named account, or raise `SignInRefused`. The commonest trigger is
    mundane and invisible: an account configured with no `sign_in_url`, which `_sign_in` correctly
    refuses — and which, swallowed, looks exactly like a successful sign-in.

    The tool's own result is returned rather than dropped, for the one caller that needs a fact only
    the tool can know: `sign_in_page`, the page the credential was typed into (`_left_sign_in_page`).
    Every other caller wants nothing from it and ignores it, which is why success stays a
    non-exception rather than becoming a value anyone has to check."""
    from glyph.tools.browser import BrowserArgs
    try:
        res = await tool.run(BrowserArgs(action="sign_in", account=account))
    except Exception as e:
        raise SignInRefused(f"{type(e).__name__}: {e}") from e
    if not (isinstance(res, dict) and res.get("ok") is True):
        raise SignInRefused(str((res or {}).get("error") or "sign-in did not succeed"))
    return res


#: How long the browser gets to leave the sign-in page before the wait gives up and drains anyway.
#: Measured at ~0.5s against the live Acme stack over three runs; this is an order of
#: magnitude of headroom, and it is spent twice per observation run and nowhere else.
_LEFT_SIGN_IN_TIMEOUT = 5.0


async def _left_sign_in_page(tool, page_url: str) -> None:
    """Wait, bounded, until the browser has left the page the credential was typed into.

    `_sign_in` returns at `domcontentloaded`, which on a client-rendered app fires before the app
    has routed anywhere. MEASURED against the live Acme stack it comes back `{"ok": True,
    "url": ".../app/login"}` — still on the login page — and the login page's own unauthenticated
    bootstrap is dispatched afterwards: a `GET /api/me` 401, the console error beside it, and the
    unhandled rejection "Request failed with status code 401". Whoever drains next collects all
    three, which is how a login page a journey never visits ends up on the list a person reads.

    NOT a settle-wait. Waiting for the network to go quiet would also swallow the app's own landing
    traffic, and that is where the measured `GET /companies/{}/null` 404 lives — the most valuable
    thing this feature has yet produced. This waits for one thing, the sign-in flow's page going
    away, and it cannot swallow any of a journey's own traffic because the journey has not started:
    every request a journey makes is issued strictly after `run_journey` is called, which is
    strictly after this returns.

    What it does NOT cover, each degrading to the old boundary rather than to an error:

    * an app that signs in WITHOUT changing the URL — content swapped in place — waits the whole
      timeout and then drains exactly where it would have anyway. That is what the bound is for and
      the only thing it is for: this runs inside a capability with no other deadline, so a wait that
      could not end would not fail an observation run, it would hang one;
    * an observation whose body read resolves after the page has gone still arrives late and is
      still filed as the journey's. The wait makes that far less likely — it is an await, so the
      dispatch happens during it — but nothing here makes it impossible;
    * the app's own post-login bootstrap is the journey's by this rule, deliberately: the browser
      has already left the sign-in page by the time it runs.

    Best-effort throughout: a tool with no page, or one that will not say where it is, is not a
    reason to refuse a run that has already signed in successfully."""
    page = getattr(tool, "_page", None)
    if page is None or not page_url:
        return
    # Read here rather than taken as a default argument: a default is bound once, at import, so the
    # bound could not be varied by the test that exists to prove there IS one.
    deadline = time.monotonic() + max(0.0, _LEFT_SIGN_IN_TIMEOUT)
    while time.monotonic() < deadline:
        try:
            if str(getattr(page, "url", "") or "") != page_url:
                return
        except Exception:               # noqa: BLE001 — a page that cannot say is not an error here
            return
        await asyncio.sleep(0.1)


def _sign_in_refusal(project_id: str, surface, reason: str) -> dict:
    """The one shape a capability refuses a failed sign-in in: narrated to the feed like every other
    step, and returned as an honest error naming the surface — never a credential."""
    _autopilot_log(project_id, f"   → could not sign in to {surface.name}: {reason}", kind="error")
    return {"ok": False, "error": f"could not sign in to surface {surface.name!r}: {reason}"}


async def _capture_design(url: str, accounts: list | None = None, account: str = "") -> list[dict]:
    """Screenshot the running app at desktop + mobile widths so the visual reviewer can judge layout
    and responsiveness. Best-effort per viewport; a failed shot is skipped, not fatal.

    `account` names an account to sign in as first (from `accounts`, the surface's project). That
    step is the one thing here that is NOT best-effort: it raises `SignInRefused` rather than
    quietly screenshotting the login page (see `SignInRefused`)."""
    from glyph.tools.browser import BrowserTool, BrowserArgs
    tool = BrowserTool(vision=True, accounts=accounts or [])
    shots: list[dict] = []
    try:
        if account:
            await _sign_in_before(tool, account)
        try:
            res = await tool.run(BrowserArgs(action="navigate", url=url))
        except Exception:
            return []                          # unreachable / bad URL / timeout → no shots (never a 500)
        if isinstance(res, dict) and res.get("ok") is False:
            return []                          # a 4xx/5xx or about:blank landing is reported, not raised

        for label, w, h in (("desktop", 1280, 800), ("mobile", 390, 844)):
            try:
                await tool._page.set_viewport_size({"width": w, "height": h})
                await tool._page.wait_for_load_state("networkidle", timeout=3000)
                b64 = await tool._screenshot_b64()
            except Exception:
                continue
            if b64:
                shots.append({"label": label, "data_url": f"data:image/png;base64,{b64}"})
    finally:
        try:
            await tool.close()
        except Exception:
            pass
    return shots


@app.post("/api/projects/{project_id}/improve/design-review")
async def improve_design_review(project_id: str, body: ImproveDesignReview):
    return await _improve_design_review_core(project_id, body.area, body.categories, body.surface_name)


async def _improve_design_review_core(project_id: str, area_label: str, categories,
                                      surface_name: str = "", *, checked: bool = False,
                                      person_asked: bool = False) -> dict:
    """A model's visual review of the running app. `checked`: see `_improve_review_core`."""
    from glyph.knowledge.improve import ProposalStore, novel_for_area
    from glyph.improve.design_review import make_design_reviewer, _VISUAL
    from glyph.knowledge.surfaces import parse
    proj = await app.state.db.get_project(project_id)
    if not proj:
        return {"ok": False, "error": "no project"}
    surface, err = await _surface_for(project_id, (surface_name or "").strip())
    if surface is None:
        return {"ok": False, "error": err}
    url = surface.url
    _autopilot_log(project_id, f"🎨 Design review — screenshotting {url}…")
    _, accounts = parse(proj.get("surfaces") or "")
    try:
        shots = await _capture_design(url, accounts=accounts, account=surface.account)
    except SignInRefused as e:
        # Reviewing the login page and then REPLACING this area's findings with what it showed is
        # worse than not reviewing at all — refuse before `replace_area` is ever reached.
        return _sign_in_refusal(project_id, surface, e.reason)
    if not shots:                              # dev server down / bad URL → clear message, never a 500
        _autopilot_log(project_id, "   → could not load the preview URL", kind="error")
        return {"ok": False, "error": f"could not load the preview URL — is the app running at {url}?"}
    cats = {c for c in categories if c in _VISUAL} or set(_VISUAL)
    _autopilot_log(project_id, "🖼️ Looking at the rendered UI…")
    # Vision needs the best model — use the main model (the utility model is a small reflection model).
    reviewer = make_design_reviewer(build_llm())
    proposals = await reviewer(area_label, url, shots, list(cats))
    full, info = await _write_model_findings(
        project_id, proposals, checked=checked, person_asked=person_asked,
        direct=lambda: ProposalStore(project_dir(project_id)).replace_area(area_label, cats, proposals,
                                                                           visual=True),
        clear=lambda st: st.clear_area(area_label, cats, visual=True),
        novel=lambda kept, fresh: novel_for_area(kept, area_label, fresh))
    _autopilot_log(project_id, _improve_result_line(proposals), kind="success")
    return {"ok": True, "reviewed": len(proposals), "url": url, **info,
            "proposals": [_board_row(p) for p in full if p.status != "dismissed"]}


async def _capture_initiative_shots(project_id: str, root: str, branch: str, orig: str) -> list[str]:
    """Before/after screenshots of a built initiative. Reuses the project's ALREADY-RUNNING preview
    server (which hot-reloads): screenshot the current branch (before), briefly check out the initiative
    branch so the dev server reloads to it (after), then restore. Held under the engine git lock and
    always restores the branch. Best-effort — no surface (or preview URL) / server down / checkout
    failure / refused sign-in → [].

    Resolved through `_surface_for`, like every other browser-driven capability (and never off
    `preview_url` directly) — a project configured with surfaces and no `preview_url` must not
    silently lose its before/after screenshots."""
    from glyph.persistence.initiative_shots import save_shot
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.smoke import http_boot_smoke
    from glyph.knowledge.surfaces import parse
    if not branch or not orig or branch == orig:
        return []
    proj = await app.state.db.get_project(project_id) or {}
    surface, _err = await _surface_for(project_id, "")
    if surface is None:
        return []
    url = surface.url
    _, accounts = parse(proj.get("surfaces") or "")
    if not (await http_boot_smoke(url)).get("passed"):        # dev server isn't up → nothing to shoot
        _autopilot_log(project_id, "   → preview server not running; skipping screenshots", kind="error")
        return []

    def _persist(pid: str, phase: str, shots: list[dict]) -> list[str]:
        labels = []
        for s in shots:
            b64 = (s.get("data_url") or "").split(",", 1)[-1]
            label = f"{phase}-{s.get('label', 'view')}"
            if b64 and save_shot(pid, label, b64):
                labels.append(label)
        return labels

    pid = None
    for p in ProposalStore(project_dir(project_id)).load():
        if (p.source or {}).get("initiative_branch") == branch:
            pid = p.id
            break
    if not pid:
        return []

    labels: list[str] = []
    async with _repo_lock(root):
        try:
            _autopilot_log(project_id, "📸 Screenshotting the current site (before)…")
            labels += _persist(pid, "before",
                               await _capture_design(url, accounts=accounts, account=surface.account))
            await _run_command(["git", "checkout", branch], root)
            cur = (await _run_command(["git", "rev-parse", "--abbrev-ref", "HEAD"], root)).strip()
            if cur == branch:
                await asyncio.sleep(5)                          # let the dev server hot-reload to the branch
                _autopilot_log(project_id, "📸 Screenshotting the built feature (after)…")
                labels += _persist(pid, "after",
                                   await _capture_design(url, accounts=accounts, account=surface.account))
        except SignInRefused as e:
            _autopilot_log(project_id, f"   → could not sign in to {surface.name}: {e.reason} "
                           "— skipping screenshots", kind="error")
        except Exception as e:
            _autopilot_log(project_id, f"   → screenshot step failed: {e}", kind="error")
        finally:
            try:
                await _run_command(["git", "checkout", orig], root)
            except Exception:
                pass
    return labels


_AUDIT_JS = """() => {
  const meta = {}; document.querySelectorAll('meta[name]').forEach(m => meta[(m.getAttribute('name')||'').toLowerCase()] = m.getAttribute('content')||'');
  const og = {}; document.querySelectorAll('meta[property^="og:"]').forEach(m => og[m.getAttribute('property')] = m.getAttribute('content')||'');
  const inputs = [...document.querySelectorAll('input:not([type=hidden]):not([type=submit]):not([type=button]), select, textarea')];
  const labelled = (el) => !!(el.getAttribute('aria-label') || el.getAttribute('aria-labelledby') || (el.id && document.querySelector('label[for="'+CSS.escape(el.id)+'"]')) || el.closest('label') || el.getAttribute('title') || el.getAttribute('placeholder'));
  const btns = [...document.querySelectorAll('button, a[role=button], [role=button]')];
  const named = (el) => !!((el.textContent||'').trim() || el.getAttribute('aria-label') || el.getAttribute('title') || el.querySelector('img[alt]:not([alt=""])'));
  let bytes = 0, reqs = 0;
  try { const r = performance.getEntriesByType('resource'); reqs = r.length; bytes = r.reduce((s,x)=>s+(x.transferSize||0),0); } catch (e) {}
  return {
    title: document.title || '',
    lang: document.documentElement.getAttribute('lang') || '',
    meta, og,
    h1_count: document.querySelectorAll('h1').length,
    images_missing_alt: [...document.querySelectorAll('img')].filter(i => !i.hasAttribute('alt')).length,
    inputs_missing_label: inputs.filter(i => !labelled(i)).length,
    buttons_missing_name: btns.filter(b => !named(b)).length,
    links: [...document.querySelectorAll('a[href]')].map(a => a.getAttribute('href')).slice(0, 200),
    request_count: reqs, transfer_bytes: bytes,
  };
}"""


async def _audit_fetch_dom(url: str, accounts: list | None = None, account: str = "") -> dict:
    """Render the page in an off-screen browser and extract the deterministic audit signals (best-effort).

    `account` names an account to sign in as first (from `accounts`). That step is the one thing here
    that is NOT best-effort — it raises `SignInRefused` rather than letting the caller audit the
    login page and then REPLACE the real findings with what it saw there (see `SignInRefused`)."""
    from glyph.tools.browser import BrowserTool, BrowserArgs
    tool = BrowserTool(vision=False, accounts=accounts or [])
    try:
        if account:
            await _sign_in_before(tool, account)
        await tool.run(BrowserArgs(action="navigate", url=url))
        try:
            await tool._page.wait_for_load_state("networkidle", timeout=4000)
        except Exception:
            pass
        # `_page.evaluate` goes straight to the page, around `BrowserTool.run` and therefore around
        # its redaction. A signed-in page can echo a submitted credential back into the DOM (a form
        # re-displaying what was typed), and these signals are persisted as findings — so the walk
        # `run` would have done is done here explicitly. It is the only such bypass on this path.
        from glyph.knowledge.surfaces import redact_obj
        return redact_obj(await tool._page.evaluate(_AUDIT_JS) or {}, accounts or [])
    except SignInRefused:
        raise                                  # a refusal must reach the caller, not become "{}"
    except Exception:
        return {}
    finally:
        try:
            await tool.close()
        except Exception:
            pass


async def _audit_check_link(url: str) -> int | None:
    """HTTP status of a link target, or None if unreachable. HEAD first, GET as a fallback (some servers
    reject HEAD)."""
    import httpx
    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=8) as c:
            r = await c.head(url)
            if r.status_code >= 400 or r.status_code == 405:
                r = await c.get(url)
            return r.status_code
    except Exception:
        return None


def _audit_check_names(check_link) -> str:
    """What this audit is actually about to check, for the feed. Announcing "links" in a run that
    skips them is a small lie the operator would later have to debug."""
    return "links · SEO · a11y · weight" if check_link is not None else "SEO · a11y · weight"


@app.post("/api/projects/{project_id}/improve/audit")
async def improve_audit(project_id: str, surface_name: str = ""):
    """Self-run product audit: audit the running site (links / SEO / accessibility / page weight) and file
    findings as prioritised 'health' proposals. Deterministic — every check is narrated to the feed."""
    return await _improve_audit_core(project_id, surface_name)


async def _improve_audit_core(project_id: str, surface_name: str = "") -> dict:
    """The audit's body, shared with `product_check(kind="audit")`. A measurement: written directly
    (`replace_health`), never second-checked."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.audit import run_audit
    from glyph.knowledge.surfaces import parse
    proj = await app.state.db.get_project(project_id)
    if not proj:
        return {"ok": False, "error": "no project"}
    surface, err = await _surface_for(project_id, (surface_name or "").strip())
    if surface is None:
        return {"ok": False, "error": err}
    url = surface.url
    _, accounts = parse(proj.get("surfaces") or "")

    async def _fetch_dom(u: str) -> dict:
        return await _audit_fetch_dom(u, accounts=accounts, account=surface.account)

    # The link checker is a bare httpx client with no cookie jar, so on a surface behind a login it
    # sees every internal link signed OUT: 401/403 on all of them, filed as "broken link" up to the
    # cap, with `replace_health` throwing away the real findings to make room. Skipping is honest;
    # handing the browser's cookies to the checker is the richer fix and is not attempted here.
    check_link = None if surface.account else _audit_check_link
    _autopilot_log(project_id, f"🔎 Auditing the running site at {url} "
                   f"({_audit_check_names(check_link)})…")
    if check_link is None:
        _autopilot_log(project_id, "   → signed-in surface: skipping the link check "
                       "(the link checker has no session, so every link would read as broken)")
    try:
        props, any_loaded = await run_audit(url, fetch_dom=_fetch_dom, check_link=check_link)
    except SignInRefused as e:
        # `replace_health` REPLACES: auditing the login page would delete the real findings.
        return _sign_in_refusal(project_id, surface, e.reason)
    if not any_loaded:
        # `dom` came back empty — the site could not be reached, not "audited clean". [] here is NOT
        # the same as [] from a real audit that found nothing, and `replace_health([])` would REPLACE
        # every proposed static finding with nothing — an outage must not erase real findings.
        _autopilot_log(project_id, "   → could not load the preview URL", kind="error")
        return {"ok": False, "error": f"could not load the preview URL — is the app running at {url}?"}
    _part = await _preview_part_name(project_id, declared=surface.part)
    for prop in props:
        prop.part = _part
    full = ProposalStore(project_dir(project_id)).replace_health(props)
    _autopilot_log(project_id, _improve_result_line(props) if props else "   → clean audit — nothing to fix",
                   kind="success")
    return {"ok": True, "found": len(props), "links_checked": check_link is not None,
            "proposals": [_board_row(p) for p in full if p.status != "dismissed"]}


async def _uxwalk_core(project_id: str, url: str, cats: set, *, cap: int, drop_home: bool = False,
                       accounts: list | None = None, account: str = "", part: str = "",
                       write: bool = True) -> tuple[list, bool]:
    """The shared deeper-UX-sensing walk (used by the on-demand endpoint AND the Steward refill): map the
    site's key routes from the homepage's links (deterministic), then run the visual reviewer on EACH
    route, narrating every step to the feed. Findings land as route-scoped `health` (audit_kind='ux')
    proposals. `drop_home` skips the "/" leg (the autonomous shift already vision-reviews the homepage via
    the subjective design review — no need to pay for it twice). Returns (fresh proposals, whether any
    route was actually walked); a walk where NOTHING loaded returns (…, False) and leaves the ledger
    untouched, so a transient outage never wipes previously-proposed UX findings.

    `account` names an account to sign in as first (from `accounts`) — for BOTH the homepage route
    discovery and each route's capture, because each of `_audit_fetch_dom`/`_capture_design` opens its
    own fresh browser tool per call, so no cookie from one carries into the next; every visit signs in
    again on its own. A refused sign-in raises `SignInRefused` straight out of this function — the
    ledger is left untouched rather than replaced with a walk of the login page.

    `part` is the surface's own declared repository, passed straight to `_preview_part_name` — see
    there for why an explicit statement beats that function's own guess."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.design_review import make_design_reviewer
    from glyph.improve.uxwalk import discover_routes, make_ux_walk
    _autopilot_log(project_id, f"🧭 UX-walk — mapping the site's routes from {url}…")
    dom = await _audit_fetch_dom(url, accounts=accounts, account=account)  # navigate the homepage once to read its <a> links
    routes = discover_routes(url, dom.get("links") or [], cap=cap)
    if drop_home:
        routes = [r for r in routes if r != "/"]          # homepage already covered by the design review
    if not routes:
        _autopilot_log(project_id, "   → no additional routes to walk")
        return [], False
    _autopilot_log(project_id, f"   → walking {len(routes)} route(s): {', '.join(routes)}")

    def _narrate(route: str, ok: bool, i: int, n: int) -> None:
        _autopilot_log(project_id, f"🎨 [{i}/{n}] reviewing {route}" + ("" if ok else " — skipped"),
                       kind="info" if ok else "error")

    async def _capture(u: str) -> list[dict]:
        return await _capture_design(u, accounts=accounts, account=account)

    walk = make_ux_walk(_capture, make_design_reviewer(build_llm()))   # vision needs the main model
    results = await walk(url, routes, list(cats), on_route=_narrate)
    if not results:                                       # nothing loaded → DON'T clobber prior findings
        _autopilot_log(project_id, "   → could not load any route", kind="error")
        return [], False
    fresh, seen = [], set()
    _part = await _preview_part_name(project_id, declared=part)   # everything from the previewed app is one repo's
    for _route, props in results:
        for p in props:
            if p.id not in seen:
                seen.add(p.id)
                p.part = _part
                fresh.append(p)
    if write:           # `write=False`: the caller writes, through the second check (Task 4)
        ProposalStore(project_dir(project_id)).replace_audit_kind("ux", fresh)
    _autopilot_log(project_id, _improve_result_line(fresh) if fresh else "   → nothing to improve on the walked routes",
                   kind="success")
    return fresh, True


@app.post("/api/projects/{project_id}/improve/uxwalk")
async def improve_uxwalk(project_id: str, surface_name: str = ""):
    """Deeper UX sensing: walk the site's key routes (discovered from the homepage) and run the visual
    design reviewer on EACH — so visual/UX findings cover the whole surface, not just the landing page.
    Every route is narrated to the feed; findings land as route-scoped `health` proposals."""
    return await _improve_uxwalk_core(project_id, surface_name)


async def _improve_uxwalk_core(project_id: str, surface_name: str = "", *, checked: bool = False,
                               person_asked: bool = False) -> dict:
    """The UX walk's body, shared with `product_check(kind="uxwalk")`. Each route is judged by a
    model, so a run's walk (`checked`) goes through the second check and the cap; the button's
    own path writes as it always did."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.design_review import _VISUAL
    from glyph.knowledge.surfaces import parse
    proj = await app.state.db.get_project(project_id)
    if not proj:
        return {"ok": False, "error": "no project"}
    surface, err = await _surface_for(project_id, (surface_name or "").strip())
    if surface is None:
        return {"ok": False, "error": err}
    url = surface.url
    _, accounts = parse(proj.get("surfaces") or "")
    try:
        fresh, any_loaded = await _uxwalk_core(project_id, url, set(_VISUAL), cap=8,
                                               accounts=accounts, account=surface.account,
                                               part=surface.part, write=not checked)
    except SignInRefused as e:
        # `replace_audit_kind` REPLACES the previous UX findings — walking the login page instead
        # would delete them and file whatever the login page happens to look like.
        return _sign_in_refusal(project_id, surface, e.reason)
    if not any_loaded:
        return {"ok": False, "error": f"could not load the preview URL — is the app running at {url}?"}
    info: dict = {}
    if checked:
        _full, info = await _write_model_findings(
            project_id, fresh, checked=True, person_asked=person_asked, direct=None,
            clear=lambda st: st.replace_audit_kind("ux", []))
    full = ProposalStore(project_dir(project_id)).load()
    return {"ok": True, "found": len(fresh), **info,
            "proposals": [_board_row(p) for p in full if p.status != "dismissed"]}


class _JourneyWatch:
    """Every part's output, sampled in the background, drained synchronously.

    `run_journey` calls `observe()` without awaiting it, deliberately: the runner is a pure evaluator
    that knows nothing of tmux or Docker, which is the only reason it is testable without a stack.
    Reading a pane IS async, so the reading happens in a task here and `observe()` hands over
    whatever arrived since it was last asked.

    A failure to READ is carried across rather than swallowed. `collect` raises `CouldNotRead`
    precisely so silent-because-unread cannot be mistaken for silent-because-nothing-happened, and
    the runner turns that into `unverifiable`; dropping it here would put the false green straight
    back. Everything else `_run_command` can throw is wrapped into the same exception, because
    `run_journey` catches that one and a bare tmux-is-not-installed would otherwise leave the
    endpoint with a 500 where it has a perfectly good answer.

    A sample is a SNAPSHOT, never a delta — `capture-pane -S -2000` and `docker compose logs --tail
    2000` both re-read the whole buffer — so the difference between two of them is computed here,
    by `_fresh`. Nothing downstream would notice if it were not: duplicates satisfy `saw` exactly as
    the originals do, so the failure is silent and paid for in the two places that count the list
    (`find_carrier`, re-tokenising every observation on every look, and `timeline[:200]`, the
    evidence a filed finding shows a person)."""

    def __init__(self, services: list, session: str, *, every: float = 0.5):
        self._services, self._session, self._every = services, session, every
        self._pending: list = []
        self._all: list = []
        self._counts: dict = defaultdict(Counter)     # part -> line -> how many are already ours
        self._error: Exception | None = None
        self._task: asyncio.Task | None = None

    async def __aenter__(self):
        # One sample first, kept only as a BASELINE. Both readers replay stored history —
        # `capture-pane -S -2000`, `docker compose logs --tail 2000` — so the first answer is up to
        # 2000 lines the journey did not cause, and every reader downstream is worse for them:
        # `find_carrier` weighs tokens the run never produced, and `timeline[:200]` — the evidence a
        # filed finding shows a person — is 200 lines from before the click, since `merge` sorts by
        # the container's own clock and those are the oldest lines there are.
        #
        # Awaited HERE rather than dropped inside the pump, because only an ordering that completes
        # before `run_journey` touches the browser can prove that what it discards is not the run's
        # own first output.
        await self._sample(keep=False)
        if self._error is None:
            self._task = asyncio.create_task(self._pump())
        return self

    async def __aexit__(self, *_exc) -> bool:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        return False

    def _fresh(self, sample: list) -> list:
        """What this sample says that the ones before it did not.

        Counted per (part, line), not held in a set: a part that printed the same line twice printed
        it twice, and `absent` is an assertion about what a part printed — collapsing genuine
        repeats would answer it with output we threw away. What is dropped is only the surplus a
        re-read produced.

        `collect`'s own `since` cannot do this job. The docker branch stamps each line with the
        container's real clock, but the tmux branch has none and stamps every line with the SAMPLE
        time (collect.py, `_read_one`) — so on the next sample the whole pane is newer than any
        watermark again. Keeping the FIRST stamp we saw a line under is also the honest one: it is
        the earliest moment we can prove it had been printed by, which is what `within:` asks."""
        out = []
        run: dict = defaultdict(Counter)
        for o in sample:
            run[o.part][o.line] += 1
            if run[o.part][o.line] > self._counts[o.part][o.line]:
                self._counts[o.part][o.line] = run[o.part][o.line]
                out.append(o)
        return out

    async def _sample(self, *, keep: bool = True) -> None:
        """Read every part once. A read that FAILED is kept in `_error` and re-raised at the next
        `observe()`, where the runner can turn it into `unverifiable` — never swallowed, baseline
        included: `collect` raises instead of returning `[]` precisely so that a part nobody could
        read cannot pass for a part that had nothing to say."""
        from glyph.journeys.collect import CouldNotRead, collect
        try:
            fresh = self._fresh(
                await collect(self._services, run_command=_run_command, session=self._session))
        except CouldNotRead as exc:
            self._error = exc
            return
        except Exception as exc:                        # noqa: BLE001 — see the class docstring
            self._error = CouldNotRead(
                "", f"the parts' output could not be read: {type(exc).__name__}: {exc}")
            return
        if keep:
            self._pending.extend(fresh)
            self._all.extend(fresh)

    async def _pump(self) -> None:
        while True:
            await self._sample()
            if self._error is not None:
                return
            await asyncio.sleep(self._every)

    def observe(self) -> list:
        if self._error is not None:
            raise self._error
        out, self._pending = self._pending, []
        return out

    def seen(self) -> list:
        """Everything this pass has produced so far — what carrier discovery compares."""
        return list(self._all)


async def _journey_run_all(project_id: str, surface, accounts: list, journeys: list) -> list:
    """Drive each journey against `surface` and report what every part did while it ran.

    Each journey runs TWICE because the carrier is discovered, never declared (spec §4.2): the value
    threading a journey through several services is the one that appears in two or more parts and
    DIFFERS between two runs. The first pass is the control and its result is thrown away; the
    second is the one that is judged, with `find_carrier` asked again on every look until it can
    name a value. That is also why `run_journey` takes a resolver rather than a value — a carrier
    cannot be known before the run that carries it has printed anything.

    The browser is driven directly, never through an agent session: a session's `BrowserTool` is
    built without accounts (`build_registry`, server.py:661) and cannot sign in at all."""
    from glyph.devenv.plan import resolve_project_plan
    from glyph.devenv.tmux import session_name
    from glyph.journeys.candidates import candidate_names
    from glyph.journeys.carrier import find_carrier
    from glyph.journeys.run import JourneyResult, run_journey
    from glyph.tools.browser import BrowserTool

    # An editor opened as a macOS app has no tmux pane, so there is no output of it to read.
    services = [s for s in resolve_project_plan(await _devenv_parts(project_id)) if s.where != "app"]
    if not services:
        # Nothing to observe is NOT "no part saw it": every cross-service assertion would come back
        # red against a stack that was never read at all, and a red journey is a filed finding.
        return [JourneyResult(name=j.name, state="unverifiable",
                              reasons=["this project has no development-environment services to "
                                       "observe — describe them in .glyph/dev-env.yaml and start "
                                       "the environment first"])
                for j in journeys]
    session = session_name(project_id)
    hints = candidate_names(_stored_scan(project_id))

    async def one_pass(journey, account: str, make_carrier=None):
        """`make_carrier` is also what makes a pass the JUDGED one, and the two cannot come apart:
        the control has no carrier by construction — it is the run the other one differs FROM — so
        judging it would stop it at the first `saw: carrier` with every later step unrun."""
        watch = _JourneyWatch(services, session)
        tool = BrowserTool(vision=False, accounts=accounts or [])
        try:
            if account:
                await _sign_in_before(tool, account)      # raises SignInRefused — never best-effort
            async with watch:
                res = await run_journey(journey, browser=tool, base_url=surface.url,
                                        observe=watch.observe, account=account,
                                        judge=make_carrier is not None,
                                        carrier=make_carrier(watch) if make_carrier else None)
            return res, watch.seen()
        finally:
            try:
                await tool.close()
            except Exception:                             # noqa: BLE001 — a stuck browser is not the answer
                pass

    def resolver_against(control: list):
        def make(watch):
            found: dict = {"value": None, "asked_of": -1}

            def carrier():
                obs = watch.seen()
                # Asked on every look until it can answer — but `find_carrier` is a pure function of
                # (observations, control, hints), so re-running it over a list that has not grown
                # cannot answer differently. It walks every token of every observation, and the
                # looks it is called from are the ones a `within` window is supposed to spend
                # WAITING for a slow part.
                if found["value"] is None and len(obs) != found["asked_of"]:
                    found["asked_of"] = len(obs)
                    found["value"] = find_carrier(obs, control, candidates=hints).value
                return found["value"]
            return carrier
        return make

    out = []
    for j in journeys:
        account = j.account or surface.account
        _autopilot_log(project_id, f"🧭 {j.name}: control pass (a carrier is what DIFFERS between "
                                   f"two runs, so there has to be a second one to differ from)…")
        _discarded, control = await one_pass(j, account)
        _autopilot_log(project_id, f"🧭 {j.name}: the run that is judged…")
        res, _obs = await one_pass(j, account, resolver_against(control))
        out.append(res)
    return out


async def _journeys_core(project_id: str, surface, accounts: list) -> dict:
    """The journey run shared by the button and the shift: read `.glyph/journeys/*.yaml`, drive each
    one against `surface`, and file what broke as `health` proposals (audit_kind='journey').

    Returns the run's own answer, which is the button's response body minus the board itself:
    `{"ok": False, "code", "error"}` for a run that wrote nothing, `{"ok": True, "found", "held",
    "unverified"}` for one that did.

    `code` is what a caller may branch on; `error` is prose for a person and may be reworded freely.
    "No journeys declared" is the one refusal that is not a failure — every project starts there —
    and telling it apart by matching the shape of `error` made this sentence a contract nothing
    here enforced. The expensive direction is not the reword: it is an outage that happens to phrase
    itself like a fresh project and is shown as one.

    `ok` carries the weight the old "did it write" flag carried. `replace_audit_kind("journey", [])`
    DELETES every proposed journey finding, so a run in which nothing could be verified — the
    environment was down, no carrier was found — has to leave the ledger exactly as it was;
    `run_audit` and `_uxwalk_core` carry the same flag for the same reason.

    `held` and `unverified` are why `ok: True` is not enough on its own. A run in which one journey
    held and two were never reached files nothing and answers `found: 0` — byte for byte the answer
    a run in which EVERY journey held gives. Those two must never read the same, so what could not
    be checked is carried explicitly rather than left to be inferred from a silence, which is the
    same split `ScanRun`, the `TimedOut` sentinel and `run.py`'s three-way outcome already make.
    Phase A gates nothing: these findings are advisory."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.journeys.model import load_journeys
    from glyph.journeys.report import findings_to_proposals, should_write
    root = await _improve_root(project_id)
    if not root:
        return {"ok": False, "code": "no-project-directory", "error": "no project directory"}
    journeys, problems = load_journeys(root)
    for problem in problems:
        # Reported, never skipped quietly: a journey that silently lost its only assertion still
        # reports green, which is the exact failure this whole capability exists to catch.
        _autopilot_log(project_id, f"   → {problem}", kind="error")
    if not journeys:
        # Two refusals, not one: a project that never wrote a journey is a starting point, while a
        # project whose every journey file is broken has lost the checks it thought it had.
        return ({"ok": False, "code": "broken-journey-files",
                 "error": "every journey file has a problem in it — see the feed"} if problems
                else {"ok": False, "code": "no-journeys",
                      "error": "no journeys declared — add one under .glyph/journeys/"})
    _autopilot_log(project_id, f"🧭 Running {len(journeys)} journey(s) against {surface.url}…")
    results = await _journey_run_all(project_id, surface, accounts, journeys)
    for r in results:
        _autopilot_log(project_id, f"   → {r.name}: {r.state}"
                       + (f" — {r.reasons[0]}" if r.reasons else ""),
                       kind={"green": "success", "red": "error"}.get(r.state, "info"))
    if not should_write(results):
        _autopilot_log(project_id, "   → nothing could be verified — leaving the previous journey "
                       "findings alone", kind="error")
        return {"ok": False, "code": "nothing-verified",
                "error": ("no journey could be verified — is the development environment running "
                          f"at {surface.url}?")}
    part = await _preview_part_name(project_id, declared=surface.part)
    fresh = findings_to_proposals(results, part=part)
    ProposalStore(project_dir(project_id)).replace_audit_kind("journey", fresh)
    unverified = [{"name": r.name, "reason": (r.reasons[0] if r.reasons else "")}
                  for r in results if r.state == "unverifiable"]
    if fresh:
        _autopilot_log(project_id, _improve_result_line(fresh), kind="success")
    elif unverified:
        # The same rule the response body obeys, in the feed the 3am shift writes to: this run found
        # nothing to file because part of it never happened, which is not the clean run it would
        # otherwise be spelled exactly like.
        _autopilot_log(project_id, f"   → {len(unverified)} journey(s) could not be checked at all "
                       f"— {unverified[0]['name']}: {unverified[0]['reason']}", kind="error")
    else:
        _autopilot_log(project_id, "   → every journey held end to end", kind="success")
    return {"ok": True, "found": len(fresh),
            "held": sum(1 for r in results if r.state == "green"), "unverified": unverified}


class JourneysConfig(BaseModel):
    surface_name: str | None = None         # '' = whichever surface `_surface_for` picks first
    account: str | None = None              # overrides the surface's own account, when set


def _journey_surface(surface, cfg: dict):
    """The surface a journey run works against, signed in as the account the SWITCH names.

    A journey may need to be somebody a surface is not — the canonical one runs `as: internal-admin`
    against a surface a visitor sees — so the switch overrides, per journey run, the account the
    surface carries for every other capability. It only overrides: a switch that names none leaves
    the surface's own account exactly where it was, or a project whose surfaces all sign in would
    have its journeys quietly signed out.

    Read in one place because both callers need it and only one of them is watched: the button and
    the shift signing in as different people is precisely the class of difference nobody notices."""
    from dataclasses import replace
    name = str(cfg.get("account") or "").strip()
    return replace(surface, account=name) if name else surface


@app.get("/api/projects/{project_id}/journeys")
async def get_journeys(project_id: str):
    """The stored surface/account a journey run is pointed at, plus the names of the journeys this
    project has declared. No enable switch any more (Task 8) — a run is always attempted, and a
    project with nothing declared simply finds nothing, silently.

    The names come from the FILES, not from anything stored: `.glyph/journeys/*.yaml` is the
    declaration, and a stored copy would go on offering a journey that was renamed on disk. A file
    with a problem in it contributes no name, exactly as it contributes no journey to a run —
    `load_journeys`' problems are reported where a run reports them, in the feed, and a name here
    that nothing can drive is worse than a name missing.

    Read by the recorder's control, which records ONE named journey and so has to know which names
    exist; a person asked to type one instead gets "no journey named 'checkut'" and no way to see
    what the choices were."""
    cfg = await app.state.db.get_journeys(project_id)
    from glyph.journeys.model import load_journeys
    root = await _improve_root(project_id)
    journeys, _problems = load_journeys(root) if root else ([], [])
    return {**cfg, "names": [j.name for j in journeys]}


@app.put("/api/projects/{project_id}/journeys")
async def set_journeys(project_id: str, body: JourneysConfig):
    from glyph.knowledge.surfaces import parse
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    if fields.get("surface_name"):
        # Refused now rather than at 3am: a name that matches nothing makes every autonomous run
        # skip with an error nobody is awake to read.
        surface, err = await _surface_for(project_id, str(fields["surface_name"]))
        if surface is None:
            return {"ok": False, "error": err}
    if fields.get("account"):
        # And the same for the account, where the 3am symptom is quieter still: an unknown name
        # signs the run in as nobody, so every journey lands on the login page, comes back
        # unverifiable, and correctly declines to write — an unchanged board and no explanation.
        proj = await app.state.db.get_project(project_id) or {}
        _, accounts = parse(proj.get("surfaces") or "")
        if not any(a.name == str(fields["account"]) for a in accounts):
            known = ", ".join(a.name for a in accounts) or "none"
            return {"ok": False, "error": f"no account named {fields['account']!r} — "
                                          f"this project has: {known}"}
    await app.state.db.set_journeys(project_id, **fields)
    return {"ok": True, **(await app.state.db.get_journeys(project_id))}


@app.post("/api/projects/{project_id}/journeys/run")
async def journeys_run(project_id: str, surface_name: str = ""):
    """Drive this project's declared journeys now and file what broke as advisory `health` findings.

    A person asking for a run IS the authorisation, exactly as `improve_audit` needs none — no
    switch to check any more (Task 8). What the stored config still contributes here is the surface
    it names, so this button and the autonomous shift cannot run against two different URLs."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.knowledge.surfaces import parse
    proj = await app.state.db.get_project(project_id)
    if not proj:
        return {"ok": False, "error": "no project"}
    cfg = await app.state.db.get_journeys(project_id)
    surface, err = await _surface_for(project_id, (surface_name or cfg.get("surface_name") or "").strip())
    if surface is None:
        return {"ok": False, "error": err}
    surface = _journey_surface(surface, cfg)
    _, accounts = parse(proj.get("surfaces") or "")
    try:
        outcome = await _journeys_core(project_id, surface, accounts)
    except SignInRefused as e:
        # `replace_audit_kind` REPLACES — driving a journey through the login page would delete the
        # real findings and file whatever the login page happened to do.
        return _sign_in_refusal(project_id, surface, e.reason)
    if not outcome.get("ok"):
        return outcome
    full = ProposalStore(project_dir(project_id)).load()
    return {**outcome, "proposals": [_board_row(p) for p in full if p.status != "dismissed"]}


def _shaped(seen: list) -> list:
    """Each recorded response with its body reduced to a value-free descriptor.

    The recorder leaves `body_shape` empty deliberately — it records and does not interpret
    (`Seen`, browser.py) — and this is the only place that fills it in. Skipped entirely and every
    response compares by status alone: two runs that returned different JSON from one endpoint read
    as identical behaviour, and the recording claims a contract neither run produced.

    Only a `response` is shaped. `shape_of` describes a response BODY; for the two error kinds
    `text` is a message, which `stable.py` reads as one, and running it through a body reducer would
    put a meaningless field in the fact's KEY — an error that carried a message in one run and none
    in the other would then be two behaviours and drop out of the recording for a reason that has
    nothing to do with the app."""
    from dataclasses import replace
    from glyph.observe.shape import shape_of
    return [replace(s, body_shape=shape_of(s.text)) if s.kind == "response" else s for s in seen]


async def _observe_one_pass(journey, *, surface, accounts: list, account: str) -> tuple[str, list]:
    """Drive `journey` once and return (the runner's own outcome, what the app did while it ran).

    Two drains, and the first one is the point of the pair. Signing in is the PRECONDITION, not the
    flow: it happens identically in both runs, so anything it provokes would survive the
    intersection and be recorded as a stable fact of a journey that never touched it.

    The first drain is a CAUSAL boundary and the second is a wall-clock one, and the difference is
    worth stating because it used to be neither:

    * the first waits for the browser to leave the page the credential was typed into
      (`_left_sign_in_page`), because `_sign_in` returns while still on it. MEASURED against the
      live Acme stack, draining at that return instead filed the login page's own
      unauthenticated bootstrap — `GET /api/me` 401, its console error, and the unhandled rejection
      "Request failed with status code 401" — as stable facts of the journey, two of them on the
      list a person reads. `POST /oauth/token`, the sign-in's own credential exchange, went the same
      way. All of that is now the sign-in's. What is still the JOURNEY's, deliberately, is the app's
      own post-login bootstrap: the browser has left the sign-in page by then, and that traffic is
      where the measured `GET /companies/{}/null` 404 lives.
    * the second happens the instant `run_journey` returns, and a step with no `expect … within`
      returns as soon as the click's own promise resolves. On the measured journey — one click, no
      assertions — nothing the click provoked had arrived yet. A journey that wants its own effect
      in the recording has to declare a `within` window; that is the runner's existing knob, and
      reaching past it from here would be a second, invisible one.

    So a recording is honestly described as "what the app did around this flow", not "what this flow
    caused". Both runs are bounded the same way, which is what keeps the comparison fair.

    `judge=False` because nothing here is judging. Observation wants both runs to take EVERY step,
    identically; a judged pass stops at the first `saw: carrier` it cannot answer (`run_journey`)
    and would leave the second half of the flow unobserved — while a journey's assertions holding or
    failing is `_journeys_core`'s question, not this one's.

    The browser is driven directly, never through an agent session: a session's `BrowserTool` is
    built without accounts (`build_registry`, server.py:661) and cannot sign in at all."""
    from glyph.journeys.run import run_journey
    from glyph.tools.browser import BrowserTool
    tool = BrowserTool(vision=False, accounts=accounts or [])
    try:
        if account:
            signed = await _sign_in_before(tool, account)  # raises SignInRefused — not best-effort
            await _left_sign_in_page(tool, str(signed.get("sign_in_page") or ""))
        tool.drain_seen()                                 # the sign-in's traffic, discarded
        res = await run_journey(journey, browser=tool, base_url=surface.url,
                                observe=lambda: [], account=account, judge=False)
        return res.state, _shaped(tool.drain_seen())
    finally:
        try:
            await tool.close()
        except Exception:                                 # noqa: BLE001 — a stuck browser is not the answer
            pass


async def _observe_core(project_id: str, *, surface, journey_name: str) -> dict:
    """Record what one declared journey actually does: sign in, drive it TWICE, and keep only the
    behaviour both runs produced.

    A DECLARED journey rather than free exploration, and the reason is load-bearing. `stable_across`
    compares two runs of the SAME flow; free exploration takes a different path every time, so its
    two recordings would have almost nothing in common and the intersection would come back empty
    for a reason that has nothing to do with the product. A journey is deterministic by
    construction — the same steps, in the same order, both times — which is the only thing that
    makes "it happened twice" mean anything.

    Nothing here judges whether the behaviour is right. `classify` reads evidence off the fact (a
    5xx, a script error, a 4xx the app fired at itself) and that is the whole of the verdict; there
    is no model call and no guess about what looks wrong.

    `ok` is what `_journeys_core`'s is: did this run WRITE. Four ways it does not, each with its own
    `code` so a caller branches on a contract rather than on prose:

    * `no-journey` — nothing to drive, or a name that matches nothing.
    * `journey-did-not-complete` — `run_journey` came back `unverifiable`, so a step never ran and
      what was observed is a PREFIX of the flow. `RecordingStore.save` cannot see this: a prefix is
      a perfectly non-empty list and would be written straight over a complete recording. Only the
      caller knows what the flow was supposed to do, which is why this check is here.
    * `not-recorded` — `save` refused, which today means the two runs shared nothing or one of them
      observed nothing at all. Its return value is READ; a `Saved` quietly discarded turns a refusal
      into "ok" over a file that still holds the previous run's facts. The reason is `save`'s, which
      is the `StableResult`'s own — "we did not observe" and "we observed and agreed on nothing" are
      opposite findings, and neither survives being reworded into "no facts".

    Both lists come back on every path, empty when there is nothing in them, so a caller reads the
    same shape whatever happened."""
    from dataclasses import asdict
    from glyph.knowledge.surfaces import parse
    from glyph.journeys.model import load_journeys
    from glyph.observe.record import RecordingStore, lists
    from glyph.observe.stable import stable_across

    def answer(code: str, error: str, facts=()) -> dict:
        split = lists(facts)
        return {"ok": code == "recorded", "code": code,
                **({"reason": error} if code == "recorded" else {"error": error}),
                "tests": [asdict(f) for f in split["tests"]],
                "attention": [asdict(f) for f in split["attention"]],
                # Reported, never filed. An unverifiable finding is one this environment cannot
                # judge — a picture absent from a development copy of a production database is an
                # artifact here and a real defect there — so it is not actionable and does not
                # belong on the board. It IS counted: a check that could not be made must not
                # vanish, or an absent finding starts reading as a clean bill of health.
                "unverifiable": [asdict(f) for f in split["unverifiable"]]}

    root = await _improve_root(project_id)
    if not root:
        return answer("no-journey", "no project directory")
    journeys, problems = load_journeys(root)
    for problem in problems:
        # Reported rather than skipped quietly, exactly as `_journeys_core` does: a journey file
        # with a problem in it contributes no journey, and a recording of a flow nobody can see is
        # worse than no recording.
        _autopilot_log(project_id, f"   → {problem}", kind="error")
    name = (journey_name or "").strip()
    journey = next((j for j in journeys if j.name == name), None)
    if journey is None:
        known = ", ".join(j.name for j in journeys) or "none"
        return answer("no-journey", f"no journey named {name!r} — this project has: {known}")
    store = RecordingStore(project_dir(project_id))
    try:
        store.path_for(journey.name)      # a name is a filename: refuse it here rather than after
    except ValueError as exc:             # two browser runs have already been paid for
        return answer("no-journey", str(exc))

    proj = await app.state.db.get_project(project_id) or {}
    _, accounts = parse(proj.get("surfaces") or "")
    account = journey.account or surface.account
    runs = []
    for i in (1, 2):
        _autopilot_log(project_id, f"👁 Observing {journey.name} against {surface.url} — run {i} of "
                                   f"2 (a behaviour that happened once may have depended on timing "
                                   f"or on data)…")
        state, seen = await _observe_one_pass(journey, surface=surface, accounts=accounts,
                                              account=account)
        if state == "unverifiable":
            _autopilot_log(project_id, f"   → run {i} could not be driven to the end — recording "
                                       f"nothing rather than half a flow", kind="error")
            return answer("journey-did-not-complete",
                          f"{journey.name} could not be driven to the end, so what was observed is "
                          f"a prefix of the flow — the previous recording is left as it was")
        _autopilot_log(project_id, f"   → run {i}: {len(seen)} thing(s) observed")
        runs.append(seen)

    result = stable_across(*runs)
    # The whole `StableResult` is handed over, not `result.facts`: `save` refuses an empty recording
    # and reports WHICH empty it was by passing on the result's own reason, and a bare list arrives
    # having forgotten. Checking emptiness here first and returning early instead would leave this
    # branch unreachable — a guard that cannot fire is a guard nobody is keeping.
    # The part is resolved HERE, where the surface that was actually driven is in hand, and stored
    # with the recording. `_file_observed` rebuilds the board from every recording on disk, so a
    # part it derived from this run's surface would be stamped on every other journey's findings
    # too — see `RecordingStore.part_of`.
    saved = store.save(journey.name, result,
                       part=await _preview_part_name(project_id, declared=surface.part))
    if not saved:
        _autopilot_log(project_id, f"   → not recorded: {saved.reason}", kind="error")
        return answer("not-recorded", saved.reason, result.facts)
    split = lists(result.facts)
    unjudged = len(split["unverifiable"])
    _autopilot_log(project_id, f"   → {len(split['tests'])} behaviour(s) to pin, "
                               f"{len(split['attention'])} for a human to look at"
                               + (f", {unjudged} this environment cannot judge" if unjudged else ""),
                   kind="success")
    filed = await _file_observed(project_id, store)
    _autopilot_log(project_id, f"   → {filed} observed finding(s) on the board", kind="success")
    return answer("recorded", saved.reason, result.facts)


async def _file_observed(project_id: str, store) -> int:
    """Put what needs a person on the improve board, and return how many items that is.

    Built from EVERY recording on disk rather than from the run that just happened. A recording is
    made one journey at a time and `replace_audit_kind` replaces the whole kind, so filing only the
    journey just driven would delete every other journey's findings — on a button nobody would
    expect to do that. The board is therefore a projection of the recordings: what a journey
    observed keeps being reported until that journey is recorded again and no longer shows it.

    That projection is also how the dangerous rule is kept, and it is worth being exact about which
    kind of "kept" this is. `replace_audit_kind(kind, [])` DELETES the kind's proposed findings, and
    a run that observed nothing produces the same empty attention list as a run whose two runs
    agreed on nothing and as a run against an app that was down. This function is never handed that
    list. It reads the FILES, and `RecordingStore.save` — which refuses an empty recording and says
    so in its return value — is the only thing that changes one, so a run that recorded nothing
    cannot move the board even if it reaches here. The call is still placed after the `Saved` check,
    because a failed run has nothing to say and should not rewrite the ledger to prove it; but the
    rule survives someone moving it, which a re-derived `if not facts` here would not.

    Each recording names its OWN repository (`RecordingStore.part_of`), because `part` decides the
    checkout a fix is branched, edited, built and gated in. Taking it from the surface THIS run was
    driven against would stamp it on every other journey's findings as well — record the api
    journey and the app journey's 500 moves into the api's repository, where the fix edits code
    that cannot contain it. The fallback for a recording that does not say (one written before this
    was stored) is what can be inferred about the PROJECT, which is the same answer whichever
    surface is being recorded; on a solution where several repositories could be it that is "" and
    `dispatch_fix_run` refuses the card loudly, which is the behaviour a wrong part hides.

    What that does NOT cover: a run that observed the WRONG thing. A prefix of a flow, or a journey
    driven against the wrong surface, produces a perfectly non-empty recording, `save` writes it,
    and its findings are filed — under that wrong surface's repository, since the recording believes
    what it was told. That is `_observe_core`'s `journey-did-not-complete` check and the surface the
    caller resolved — neither of them is visible from here.

    The cost, stated plainly: a recording of a flow nobody has driven for a month still files its
    findings, because nothing here can know the app has moved on. The fix for a stale one is to
    record it again — or to delete the file, exactly as deleting `improve/` is the only way to
    un-sweep."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.observe.record import lists
    from glyph.observe.report import AUDIT_KIND, findings_to_proposals
    fresh: list = []
    inferred: str | None = None    # asked for at most once, and only when a recording does not say
    for name in store.names():     # for itself: on a real solution that answer is a walk of every
        part = store.part_of(name)  # repository's source tree, and once every journey has been
        if not part and inferred is None:      # recorded once, nothing ever needs it again
            inferred = await _preview_part_name(project_id)
        fresh += findings_to_proposals(lists(store.load(name))["attention"],
                                       journey=name, part=part or inferred or "")
    ProposalStore(project_dir(project_id)).replace_audit_kind(AUDIT_KIND, fresh)
    return len(fresh)


@app.post("/api/projects/{project_id}/observe/run")
async def observe_run(project_id: str, journey: str = "", surface_name: str = ""):
    """Record what a declared journey actually does, twice over, and keep what both runs agreed on.

    A person asking for a run IS the authorisation, exactly as `improve_audit` needs none. Refusals
    are HTTP 200 with an error the operator can act on — a surface that does not exist, a journey
    that does not, a sign-in that did not succeed — because every one of them is a thing to go and
    fix rather than a fault in the server.

    The per-project journeys switch governs the autonomous shift, not this button — but it also says
    WHICH app a journey is driven against and as WHOM, and this reads it for exactly that, the way
    `journeys_run` and `_autopilot_journey_refill` do. It drives the same `.glyph/journeys/*.yaml`
    files they do, so a recorder taking `_surface_for("")`'s first surface would record one app
    under the name of a journey judged green against another (`_journey_surface`). A surface named
    in the request still wins: a person naming one is answering the same question the switch
    answers."""
    proj = await app.state.db.get_project(project_id)
    if not proj:
        return {"ok": False, "error": "no project"}
    cfg = await app.state.db.get_journeys(project_id)
    surface, err = await _surface_for(project_id,
                                      (surface_name or cfg.get("surface_name") or "").strip())
    if surface is None:
        return {"ok": False, "error": err}
    surface = _journey_surface(surface, cfg)
    try:
        outcome = await _observe_core(project_id, surface=surface, journey_name=journey)
    except SignInRefused as e:
        # Refused rather than recorded: the login page is a real, non-empty, entirely wrong
        # recording, and `save` would write it over the journey's without complaint.
        return _sign_in_refusal(project_id, surface, e.reason)
    if not outcome.get("ok"):
        # No board on a refusal, exactly as `journeys_run` gives none: a run that deliberately left
        # the ledger alone would otherwise hand back a freshly-read board, and a panel that sets its
        # state from whatever came back cannot tell that from a run that cleared it.
        return outcome
    from glyph.knowledge.improve import ProposalStore
    full = ProposalStore(project_dir(project_id)).load()
    return {**outcome, "proposals": [_board_row(p) for p in full if p.status != "dismissed"]}


class GauntletConfig(BaseModel):
    enabled: bool | None = None
    reference_kind: str | None = None       # 'url' | 'image' | 'research'
    reference_value: str | None = None      # the URL, or the named thing ("Diablo 2")
    tier: str | None = None                 # the bar ("AAA", "Linear-level polish")
    max_rounds: int | None = None


@app.get("/api/projects/{project_id}/gauntlet")
async def get_gauntlet(project_id: str):
    cfg = await app.state.db.get_gauntlet(project_id)
    cfg["reference_shots"] = [s["label"] for s in _reference_shots(project_id)]
    return cfg


@app.put("/api/projects/{project_id}/gauntlet")
async def set_gauntlet(project_id: str, body: GauntletConfig):
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    if "max_rounds" in fields:
        fields["max_rounds"] = max(1, min(int(fields["max_rounds"]), 10))   # a bound on the bound
    if "reference_kind" in fields and fields["reference_kind"] not in ("", "url", "image", "research"):
        return {"ok": False, "error": "unknown reference kind"}
    await app.state.db.set_gauntlet(project_id, **fields)
    return {"ok": True, **(await app.state.db.get_gauntlet(project_id))}


@app.post("/api/projects/{project_id}/gauntlet/reference")
async def set_gauntlet_reference(project_id: str):
    """Capture the quality bar as IMAGES, from whatever kind of reference is configured:
      url      — screenshot the page (desktop + mobile), the same capture the design review uses;
      research — Glyph searches the web for the named thing ("Diablo 2") and captures what it finds,
                 so the bar can be something well-known you don't have a link to.
    'image' references are uploaded directly and need no capture here. Feed-narrated throughout."""
    from glyph.persistence import initiative_shots
    cfg = await app.state.db.get_gauntlet(project_id)
    kind, value = (cfg.get("reference_kind") or ""), (cfg.get("reference_value") or "").strip()
    if not value:
        return {"ok": False, "error": "set what the reference IS first"}
    ref_id = f"__reference__{project_id}"
    shots: list[dict] = []
    if kind == "url":
        _autopilot_log(project_id, f"🎯 Capturing the quality bar from {value}…")
        shots = await _capture_design(value)
    elif kind == "research":
        _autopilot_log(project_id, f"🎯 Researching what '{value}' looks like, to use as the bar…")
        urls = await _research_reference_urls(project_id, value)
        for u in urls[:3]:
            shots += await _capture_design(u)
    else:
        return {"ok": False, "error": "this reference kind is set directly, not captured"}
    if not shots:
        _autopilot_log(project_id, "   → could not capture a reference", kind="error")
        return {"ok": False, "error": "could not capture anything to use as the bar"}
    # Stage the new bar BEFORE destroying the old one: save_shot swallows its errors, so deleting first
    # could leave the project with no reference at all after a capture that looked like it worked.
    staged = f"{ref_id}__staging"
    initiative_shots.delete_shots(staged)
    labels = []
    for i, s in enumerate(shots[:6]):
        label = f"ref-{i}-{s.get('label', 'view')}"
        if initiative_shots.save_shot(staged, label, s["data_url"].split(",", 1)[-1]):
            labels.append(label)
    if not labels:
        initiative_shots.delete_shots(staged)
        _autopilot_log(project_id, "   → could not store the reference — the old bar is untouched",
                       kind="error")
        return {"ok": False, "error": "could not store the captured reference"}
    initiative_shots.delete_shots(ref_id)                     # only now: replace the bar, never mix two
    for label in labels:
        initiative_shots.save_shot(ref_id, label, initiative_shots.read_shot_b64(staged, label))
    initiative_shots.delete_shots(staged)
    await app.state.db.set_gauntlet(project_id, reference_note=f"{kind}: {value}")
    _autopilot_log(project_id, f"   → bar set from {len(labels)} reference image(s)", kind="success")
    return {"ok": True, "shots": labels}


async def _research_reference_urls(project_id: str, subject: str, want: int = 3) -> list[str]:
    """SEARCH the web for pages that show what `subject` looks like.

    This used to ask the utility model to recall URLs from memory — which is exactly what the search
    tool's own description warns against ("Prefer this over guessing URLs"), and hopeless for the small
    model that role usually runs: it produced nothing parseable, so the bar could never be captured.
    Now it searches for real, and only the ranking is heuristic. One host per URL so the bar isn't six
    shots of the same site."""
    from glyph.tools.search import SearchTool, SearchArgs
    from urllib.parse import urlparse
    tool = SearchTool(providers=_search_providers())
    out: list[str] = []
    hosts: set[str] = set()
    for query in (f"{subject} screenshots", f"{subject} official site"):
        if len(out) >= want:
            break
        try:
            res = await tool.run(SearchArgs(query=query, max_results=8))
        except Exception:
            continue
        if not res.get("ok", True):
            _autopilot_log(project_id, f"   → web search unavailable: {res.get('error', '')[:120]}",
                           kind="error")
            continue
        for r in res.get("results") or []:
            url = (r.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            host = urlparse(url).netloc.lower()
            if host in hosts:
                continue
            hosts.add(host)
            out.append(url)
            if len(out) >= want:
                break
    if out:
        _autopilot_log(project_id, f"   → looking at: {', '.join(out)}")
    else:
        _autopilot_log(project_id, f"   → found no pages showing '{subject}'", kind="error")
    return out


@app.post("/api/projects/{project_id}/improve/usertest")
async def improve_usertest(project_id: str, surface_name: str = ""):
    """Test the product like a real user: open a session where Glyph drives the browser through the key
    flows (serving the goal/charter), reports what breaks/confuses, and files the findings as health
    proposals when done. Returns the session to watch."""
    return await _improve_usertest_core(project_id, surface_name)


async def _improve_usertest_core(project_id: str, surface_name: str = "") -> dict:
    """The user test's body, shared with `product_check(kind="usertest")` — in words only, never on
    a rhythm, and refused in an unattended run (`_product_check_runner` decides that)."""
    import uuid as _uuid
    from glyph.improve.usertest import usertest_instructions
    root = await _improve_root(project_id)
    if not root:
        return {"ok": False, "error": "set a project folder first"}
    proj = await app.state.db.get_project(project_id) or {}
    surface, err = await _surface_for(project_id, (surface_name or "").strip())
    if surface is None:
        return {"ok": False, "error": err}
    url = surface.url
    if surface.account:
        # improve_audit/uxwalk/design_review drive the browser directly, so the accounts they
        # construct their BrowserTool with are the project's real ones and sign_in genuinely works.
        # improve_usertest instead hands the browser to a SESSION, and the session's BrowserTool is
        # built by build_registry() with no accounts at all — telling the model to sign in here would
        # only burn turns on a tool call that always answers "no account named X (known: none
        # configured)". An honest refusal beats a confident failure the model has to improvise around.
        return {"ok": False, "error": (
            f"surface {surface.name!r} signs in as {surface.account!r}, and a user-test session "
            "cannot sign in yet — the session's browser tool is not given the project's accounts. "
            "Use Audit, UX walk or Design review for this surface, or run the user test against a "
            "surface that needs no account.")}
    charter = ((await app.state.db.get_steward(project_id)).get("charter") or "").strip()
    goal = charter or (proj.get("goal") or "").strip()
    directive = (
        f"Act as a real user of this product at {url} and test it. "
        + (f"The product's goal/charter (so you test what matters):\n{goal[:1500]}\n\n" if goal else "")
        + usertest_instructions())
    session_id = _uuid.uuid4().hex
    await app.state.db.create_session(session_id, project_id, "Test the product as a user", kind="usertest")
    await app.state.db.set_session_working_dir(session_id, root)
    await app.state.engine.enqueue(session_id, project_id, directive, verify=False)
    return {"ok": True, "session_id": session_id}


async def _capture_page_text(url: str, accounts: list | None = None, account: str = "") -> str:
    """The visible body text of the running app — feeds the goal-gap finder (blog freshness, CTAs, etc.).
    Best-effort: an unreachable URL just yields ''.

    `account` signs in first, the same way `_capture_design` does — reading a login form's text and
    calling it "the product" is how a goal-gap analysis ends up proposing the product build a login
    page it already has. The refusal is not swallowed (see `SignInRefused`); the caller decides."""
    from glyph.tools.browser import BrowserTool, BrowserArgs
    tool = BrowserTool(vision=False, accounts=accounts or [])
    try:
        if account:
            await _sign_in_before(tool, account)
        res = await tool.run(BrowserArgs(action="navigate", url=url))   # navigate returns the _read() payload
        return ((res or {}).get("text", "") or "")[:6000]
    except SignInRefused:
        raise
    except Exception:
        return ""
    finally:
        try:
            await tool.close()
        except Exception:
            pass


# ---- goal-gap initiatives -------------------------------------------------
@app.post("/api/projects/{project_id}/improve/initiatives")
async def find_project_initiatives(project_id: str):
    """On-demand goal-gap analysis: hold the site up to its GOAL (+ rendered page) and propose
    concrete initiatives (features to add / content to refresh). Propose-only — the human decides."""
    return await _improve_initiatives_core(project_id)


async def _improve_initiatives_core(project_id: str, *, checked: bool = False,
                                    person_asked: bool = False) -> dict:
    """The goal-gap finder's body. `checked`: see `_improve_review_core`."""
    from glyph.knowledge.improve import ProposalStore, novel_initiatives
    from glyph.improve.initiatives import make_initiative_finder
    proj = await app.state.db.get_project(project_id)
    if not proj:
        return {"ok": False, "error": "no project"}
    goal = (proj.get("goal") or "").strip()
    if not goal:
        return {"ok": False, "error": "set a Goal for this project first — it anchors the analysis"}
    parts = await _project_repo_parts(project_id)
    if not parts:
        return {"ok": False, "error": "no project directory"}
    _autopilot_log(project_id, "🎯 Looking for goal-gap initiatives — reading the site vs. your goal…")
    # Resolved exactly like `_autopilot_initiative_refill` does (`_autopilot_surface`): this button
    # and the Steward's shift must not disagree about which URL "the product" is.
    surface, accounts = await _autopilot_surface(project_id)
    url = surface.url if surface else ""
    shots, page_text, sign_in_refused = await _product_evidence(project_id, surface, accounts)
    if url and not shots and not sign_in_refused:
        # A refused sign-in already logged its own SPECIFIC, honest reason above — this generic line
        # is a dev-server diagnosis and would be flatly wrong for a credential problem.
        _autopilot_log(project_id, "   → couldn't load the preview URL; analysing the goal without a live look", kind="error")
    finder = make_initiative_finder(build_llm())
    proposals = await finder(goal, shots, page_text)
    full, info = await _write_model_findings(
        project_id, proposals, checked=checked, person_asked=person_asked,
        direct=lambda: ProposalStore(project_dir(project_id)).replace_initiatives(proposals),
        clear=lambda st: st.replace_initiatives([]), novel=novel_initiatives)
    _autopilot_log(project_id, _improve_result_line(proposals), kind="success")
    return {"ok": True, "found": len(proposals), **info,
            "proposals": [_board_row(p) for p in full if p.status != "dismissed"]}


@app.post("/api/projects/{project_id}/improve/proposals/{proposal_id}/build")
async def build_initiative(project_id: str, proposal_id: str):
    """Manually build one initiative now (the same autonomous build autopilot would run) — opens the
    live session to watch. The result lands on its branch as 'review' for accept/reject."""
    from glyph.improve.dispatch import dispatch_initiative_build
    return await dispatch_initiative_build(app.state.db, app.state.engine, project_id, proposal_id,
                                           run_command=_run_command)


@app.post("/api/projects/{project_id}/improve/proposals/{proposal_id}/accept")
async def accept_initiative(project_id: str, proposal_id: str):
    """Accept a built initiative: merge its branch locally, or open a PR for a GitHub project.

    Resolved the way every other proposal-scoped action here does (see `_root_for_proposal`): from
    the proposal's OWN part, not the project's default root — this merges/PRs a branch that lives in
    the repository the initiative was actually built in, not whichever one is first/default."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.merge import merge_fix
    store = ProposalStore(project_dir(project_id))
    p = next((x for x in store.load() if x.id == proposal_id), None)
    if p is None or p.category != "initiative":
        return {"ok": False, "error": "no such initiative"}
    if p.status != "review":
        return {"ok": False, "error": "this initiative isn't awaiting review"}
    root, err = await _root_for_proposal(project_id, p)
    if err:
        return err
    branch = (p.source or {}).get("initiative_branch") or (p.source or {}).get("fix_branch")
    repo = await _github_repo_for_project(project_id, root)
    async with _repo_lock(root):
        if repo:
            res = await _repo_manager().push_and_open_pr(
                repo["slug"], branch, base=await _work_branch(project_id) or None,
                title=f"Initiative: {p.title}",
                body=f"{p.rationale}\n\n{p.planned_change}\n\n🤖 Built autonomously by Glyph's improve autopilot.")
            if res.get("ok"):
                store.set_status(proposal_id, "accepted")
                _record_outcome(project_id, proposal_id, accepted=True)
            return res
        res = await merge_fix(root, p.to_dict(), run_command=_run_command)
    if res.get("ok"):
        store.set_status(proposal_id, "accepted")
        _record_outcome(project_id, proposal_id, accepted=True)
    return res


@app.post("/api/projects/{project_id}/improve/proposals/{proposal_id}/reject")
async def reject_initiative(project_id: str, proposal_id: str):
    """Reject a built initiative: discard its feature branch and mark it rejected.

    A repository is resolved (via `_root_for_proposal`, same as `accept_initiative`) ONLY when there
    is actually a branch to delete — an initiative that never got that far has nothing to touch, and
    resolving one anyway would turn a harmless reject on a part-less proposal into a spurious refusal."""
    from glyph.knowledge.improve import ProposalStore
    from glyph.improve.merge import delete_branch
    from glyph.persistence.initiative_shots import delete_shots
    store = ProposalStore(project_dir(project_id))
    p = next((x for x in store.load() if x.id == proposal_id), None)
    if p is None or p.category != "initiative":
        return {"ok": False, "error": "no such initiative"}
    branch = (p.source or {}).get("initiative_branch") or (p.source or {}).get("fix_branch")
    if branch:
        root, err = await _root_for_proposal(project_id, p)
        if err:
            return err
        async with _repo_lock(root):
            res = await delete_branch(root, branch, run_command=_run_command)
    else:
        res = {"ok": True}
    _record_outcome(project_id, proposal_id, accepted=False)   # rejected → learn from it
    store.set_status(proposal_id, "rejected")
    delete_shots(proposal_id)                            # the branch is gone; its screenshots are moot
    return {"ok": True, "branch_deleted": res.get("ok", False)}


@app.post("/api/projects/{project_id}/improve/proposals/{proposal_id}/preview")
async def recapture_initiative(project_id: str, proposal_id: str):
    """(Re)capture before/after screenshots of a built initiative — the on-demand path when the preview
    server wasn't up during the autonomous build, or to refresh them.

    Resolved via `_root_for_proposal`, same as the other initiative actions: the branch being shot
    lives in the initiative's own part, not necessarily the project's default repository."""
    from glyph.knowledge.improve import ProposalStore
    store = ProposalStore(project_dir(project_id))
    p = next((x for x in store.load() if x.id == proposal_id), None)
    if p is None or p.category != "initiative":
        return {"ok": False, "error": "no such initiative"}
    if p.status != "review":
        return {"ok": False, "error": "this initiative isn't awaiting review"}
    root, err = await _root_for_proposal(project_id, p)
    if err:
        return err
    src = p.source or {}
    labels = await _capture_initiative_shots(project_id, root, src.get("initiative_branch", ""),
                                             src.get("orig_branch", ""))
    if labels:
        store2 = ProposalStore(project_dir(project_id))
        props = store2.load()
        for x in props:
            if x.id == proposal_id:
                x.source = {**(x.source or {}), "review_shots": labels}
        store2.save(props)
    return {"ok": bool(labels), "shots": labels,
            "error": "" if labels else "could not capture — is the preview server running?"}


@app.get("/api/projects/{project_id}/improve/proposals/{proposal_id}/shot/{label}.png")
async def get_initiative_shot(project_id: str, proposal_id: str, label: str):
    from glyph.persistence.initiative_shots import shot_path
    from fastapi.responses import FileResponse, Response
    p = shot_path(proposal_id, label)
    if not p:
        return Response(status_code=404)
    return FileResponse(str(p), media_type="image/png")


class ImproveResearch(BaseModel):
    area: str = ""


@app.post("/api/projects/{project_id}/improve/research")
async def improve_research(project_id: str, body: ImproveResearch):
    return await _improve_research_core(project_id, body.area)


async def _improve_research_core(project_id: str, area_label: str, *, checked: bool = False,
                                 person_asked: bool = False) -> dict:
    """Web research for one area. `checked`: see `_improve_review_core`."""
    from glyph.knowledge.improve import ProposalStore, novel_for_area
    from glyph.improve.research import make_researcher
    from glyph.tools.search import SearchTool, SearchArgs
    # Resolved from the AREA, which on a multi-repo project names its own repository. Reading it
    # against the project's single root looked one repository up inside another.
    root, area, err = await _area_root(project_id, area_label)
    if err:
        return err
    code = _read_area_code(root, area)
    tool = SearchTool(providers=_search_providers())

    async def search_fn(q: str):
        r = await tool.run(SearchArgs(query=q, max_results=6))
        return r.get("results", []) if r.get("ok") else []

    _autopilot_log(project_id, f"🔎 Researching {area_label or 'the project'} — searching the web…")
    util = LLM_SETTINGS.get("utility_model") or LLM_SETTINGS.get("model")
    research = make_researcher(build_llm(util), search_fn)
    proposals = await research(area_label, code)
    full, info = await _write_model_findings(
        project_id, proposals, checked=checked, person_asked=person_asked,
        direct=lambda: ProposalStore(project_dir(project_id)).replace_area(area_label, {"research"},
                                                                           proposals),
        clear=lambda st: st.clear_area(area_label, {"research"}),
        novel=lambda kept, fresh: novel_for_area(kept, area_label, fresh))
    _autopilot_log(project_id, _improve_result_line(proposals), kind="success")
    return {"ok": True, "reviewed": len(proposals), **info,
            "proposals": [_board_row(p) for p in full if p.status != "dismissed"]}


@app.get("/api/sessions/{session_id}/blueprint")
async def get_blueprint(session_id: str):
    from glyph.agent.report import one_line
    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
    session = await app.state.db.get_session(session_id)
    if not session:
        return {"nodes": []}
    base = resolve_blueprint_base(session.get("working_dir") or "", project_dir(session["project_id"]), session_id)
    store = BlueprintStore(base)
    store.reconcile_done(session_id)  # repair legacy trees: roll parents up to done from existing children
    nodes = store.list_nodes(session_id)
    return {"plan": store.get_plan_record(session_id),
            "nodes": [{"id": n.id, "title": n.title, "status": n.status,
                       "acceptance": n.acceptance, "interfaces": n.interfaces,
                       "parent": n.parent, "children": n.children, "delegation_id": n.delegation_id,
                       "check_results": n.check_results, "unjudged": n.unjudged,
                       "fix_rounds": n.fix_rounds, "fix_for": n.fix_for, "after": n.after,
                       "report": n.report, "report_line": one_line(n.report),
                       "cancel_reason": n.cancel_reason, "added_by": n.added_by} for n in nodes]}


@app.get("/api/sessions/{session_id}/scope")
async def get_scope(session_id: str):
    from glyph.knowledge.blueprint import BlueprintStore
    from glyph.knowledge.scope import SCOPE_DIMENSIONS, resolve_scope_dimension
    session = await app.state.db.get_session(session_id)
    if not session:
        return {"dimensions": []}
    sc = BlueprintStore(project_dir(session["project_id"])).get_scope(session_id)
    # Build a lookup from canonical key → stored entry (handles old Danish-keyed data)
    canonical_sc: dict = {}
    for stored_key, entry in sc.items():
        canonical = resolve_scope_dimension(stored_key)
        if canonical is not None:
            canonical_sc[canonical] = entry
    dims = []
    for key, label in SCOPE_DIMENSIONS:
        e = canonical_sc.get(key)
        if not e:
            status, value = "missing", ""
        elif e.get("skipped"):
            status, value = "skipped", e.get("value", "")
        else:
            status, value = "covered", e.get("value", "")
        dims.append({"key": key, "label": label, "status": status, "value": value,
                     "guessed": bool(e.get("guessed", False)) if e else False})
    # A ledger-backed build is scoped in the requirements ledger, and the eight dimensions are only
    # drafted from it when the next phase starts. Without this the Plan tab read 0 of 8 for the whole
    # interview and after the confirmation, called it "No plan yet", and offered no Continue.
    from glyph.knowledge.project_spec import SpecStore
    from glyph.knowledge.requirements import LedgerStore
    from dataclasses import asdict
    pdir = project_dir(session["project_id"])
    ss = SpecStore(pdir)
    spec_active = ss.exists(session_id)
    spec_payload = None
    if spec_active:
        spec_obj = ss.load(session_id)
        spec_payload = {"active": True, **asdict(spec_obj)}
    ls = LedgerStore(pdir)
    active = ls.exists(session_id) and not spec_active
    ledger = {"active": active, "confirmed": bool(active and ls.load(session_id).confirmed)}
    return {"dimensions": dims, "ledger": ledger, "spec": spec_payload}


class ScopeDraft(BaseModel):
    description: str = ""


@app.post("/api/sessions/{session_id}/scope/draft")
async def draft_scope(session_id: str, body: ScopeDraft):
    """Fill in every scope dimension the description supports, in ONE model call, each marked as a
    guess. What it cannot support stays missing — that is the point: you review and correct instead
    of answering eight questions from nothing."""
    from glyph.knowledge.blueprint import BlueprintStore
    from glyph.knowledge.scope_draft import make_drafter
    session = await app.state.db.get_session(session_id)
    if not session:
        return {"ok": False, "error": "no such session"}
    text = (body.description or "").strip()
    if not text:
        return {"ok": False, "error": "describe the project first"}
    util = LLM_SETTINGS.get("utility_model") or LLM_SETTINGS.get("model")
    try:
        drafted = await make_drafter(build_llm(util))(text)
    except Exception as exc:
        # a failed draft must still leave the user with a usable (if empty) scope to fill in by hand
        import logging
        drafted = {}
        logging.warning("Scope draft failed (%s); leaving every dimension for you to fill in.", exc)
    store = BlueprintStore(project_dir(session["project_id"]))
    for key, value in drafted.items():
        store.set_scope(session_id, key, value, guessed=True)
    return {"ok": True, "drafted": sorted(drafted), **(await get_scope(session_id))}


class ScopeEdit(BaseModel):
    value: str = ""
    skipped: bool = False


@app.patch("/api/sessions/{session_id}/scope/{dimension}")
async def patch_scope(session_id: str, dimension: str, body: ScopeEdit):
    """Accept, correct, or mark-not-applicable one dimension. Any hand edit clears `guessed` — it is
    a stated answer now."""
    from glyph.knowledge.blueprint import BlueprintStore
    from glyph.knowledge.scope import resolve_scope_dimension
    session = await app.state.db.get_session(session_id)
    if not session:
        return {"ok": False, "error": "no such session"}
    key = resolve_scope_dimension(dimension)
    if key is None:
        return {"ok": False, "error": f"unknown scope dimension '{dimension}'"}
    BlueprintStore(project_dir(session["project_id"])).set_scope(
        session_id, key, body.value.strip(), skipped=body.skipped, guessed=False)
    return {"ok": True, **(await get_scope(session_id))}


@app.get("/api/sessions/{session_id}/messages")
async def get_messages(session_id: str):
    return await app.state.db.get_messages(session_id)


@app.get("/api/sessions/{session_id}/pending")
async def get_pending(session_id: str):
    """Prompts currently awaiting the user (clarify / blocked task / approval / password / plan / verify
    escalation) so the frontend can re-show them after a refresh — the run is still blocking on the answer."""
    return {"pending": await _pending_prompts(session_id)}


async def _pending_prompts(session_id: str) -> list[dict]:
    """Prompts awaiting the person in one session, as the pending endpoint serves them: the
    approvals registry's payloads, less any decision card whose task is no longer blocked. The ONE
    reading `get_pending`, the sessions list, the overview and `session_needs_you` all share, so
    they cannot disagree about who needs you."""
    pending = approvals.pending(session_id)
    if any(p.get("type") == "blocked_task" for p in pending):
        # A decision card is a question only while its task is blocked: whatever moved the task on
        # without answering it (a later round, task_status, a split) must not bring it back here.
        bp, _session = await _task_store(session_id)
        if bp is not None:
            def _still_blocked(p) -> bool:
                node = bp.get_node(session_id, p.get("task_id") or "")
                return node is None or node.status == "blocked"
            pending = [p for p in pending if p.get("type") != "blocked_task" or _still_blocked(p)]
    return pending


async def _needs_you(session_id: str) -> int:
    """How many prompts wait on the person in this session (`_pending_prompts`)."""
    return len(await _pending_prompts(session_id))


#: session id -> the count last sent in `session_needs_you`, so a change is said once and a
#: prompt that comes and goes in one breath is not said at all.
_NEEDS_YOU_SENT: dict[str, int] = {}
#: session id -> a lock, so two changes of one session are counted and sent in order. Kept for
#: the life of the process (one small Lock per session that ever had a prompt): dropping it while a
#: second recount waited on it would let a third run beside the second.
_NEEDS_YOU_LOCKS: dict[str, asyncio.Lock] = {}
_NEEDS_YOU_TASKS: set[asyncio.Task] = set()


def _prompts_changed(session_id: str) -> None:
    """The approvals registry's hook: a prompt of `session_id` was raised or settled. Recounts and
    broadcasts `session_needs_you` when the count moved — so a session waiting on the person in
    ANOTHER project than the one on screen says so from anywhere (C4). Synchronous (the registry
    is), so the recount is scheduled; never raises into the code that raised the prompt."""
    if not session_id:
        return
    try:
        task = asyncio.get_running_loop().create_task(_announce_needs_you(str(session_id)))
    except RuntimeError:
        return                                  # no loop: nobody is listening either
    _NEEDS_YOU_TASKS.add(task)
    task.add_done_callback(_NEEDS_YOU_TASKS.discard)


async def _announce_needs_you(session_id: str) -> None:
    lock = _NEEDS_YOU_LOCKS.setdefault(session_id, asyncio.Lock())
    first_wait = False
    async with lock:
        try:
            count = await _needs_you(session_id)
        except Exception:                        # noqa: BLE001 — the registry is the fallback
            count = len(approvals.pending(session_id))
        before = _NEEDS_YOU_SENT.get(session_id, 0)
        if before == count:
            return
        if count:
            _NEEDS_YOU_SENT[session_id] = count
        else:
            _NEEDS_YOU_SENT.pop(session_id, None)
        from glyph.agent.events import SessionNeedsYou
        try:
            project_id = ((await app.state.db.get_session(session_id)) or {}).get("project_id") or ""
        except Exception:                        # noqa: BLE001 — the count still goes out
            project_id = ""
        hub.broadcast(SessionNeedsYou(session_id=session_id, project_id=project_id,
                                      count=count).model_dump())
        if count > before:                       # a prompt came; one that was answered is not news
            try:
                pending = await _pending_prompts(session_id) if count else []
            except Exception:                    # noqa: BLE001 — a generic body beats no push
                pending = []
            prompt_kind = str((pending[-1] if pending else {}).get("type") or "")
            task = asyncio.get_running_loop().create_task(
                _push_all("needs_you", session_id, project_id, prompt_kind=prompt_kind))
            _NEEDS_YOU_TASKS.add(task)
            task.add_done_callback(_NEEDS_YOU_TASKS.discard)
            first_wait = count > 0
    # A Glyph chat enters the person's list the first time it waits on them; a done one stays done
    # (only the person reopens). Outside the count's lock, which guards only the count's order:
    # `mark_listed` is its own once-only gate (it matches an unlisted row), so one caller says it.
    if first_wait:
        try:
            if await app.state.db.mark_listed(session_id):
                await _broadcast_open_chat_added(session_id)
        except Exception as exc:                 # noqa: BLE001 — the count already went out
            import logging
            logging.warning("Could not list chat %s on its first wait: %s", session_id, exc)


async def _list_chats_waiting_now(db) -> None:
    """Every chat with a prompt waiting on the person right now enters the open list — at boot, so
    the migration's "waiting right now" rule and a restart's catch-up are this one code. Only the
    approvals registry can hold a prompt, so only its sessions can be waiting."""
    for sid in dict.fromkeys(p.get("session_id") for p in approvals.pending()):
        if sid and await _needs_you(str(sid)) > 0:
            await db.mark_listed(str(sid))


approvals.on_change = _prompts_changed


_push_gate = PushGate()
_PUSH_KINDS = {"done": "finished", "error": "failed"}


async def _push_all(kind: str, session_id: str, project_id: str, prompt_kind: str = "") -> None:
    """Tell every phone that a session needs the person, finished or failed. Never raises: a push
    is a courtesy and must not reach the run that caused it."""
    try:
        db = app.state.db
        if not await db.list_push_subscriptions():
            return
        if not _push_gate.allow(session_id, kind):
            return
        session = await db.get_session(session_id) or {}
        project = await db.get_project(project_id or session.get("project_id") or "") or {}
        title = session.get("title") or "Session"
        project_id = project_id or session.get("project_id") or ""
        name = project.get("name") or "Glyph"
        await push_fan_out(
            db, kind,
            lambda sub: payload_for(kind, name, title, session_id, project_id, sub.get("origin_url") or "",
                                    prompt_kind),
            urgency="high" if kind == "needs_you" else "normal")
    except Exception:                            # noqa: BLE001
        traceback.print_exc()


async def _push_on_run_end(session_id: str, project_id: str, status: str, reason: str = "") -> None:
    """`reason` is the engine's word for a run that ended needing the person without raising a card:
    "stuck" (also every `blocked` end) or "plan_review" (a plan waits for Run the plan)."""
    if status == "blocked" or (status == "done" and reason == "stuck"):
        kind, prompt_kind = "needs_you", "stuck"
    elif status == "done" and reason == "plan_review":
        kind, prompt_kind = "needs_you", "plan_review"
    else:
        kind, prompt_kind = _PUSH_KINDS.get(status), ""
    if not kind:
        return
    # A card still standing (a blocked task, a branch conflict) already sent "needs you"; "Done" or
    # "Is stuck" under the same tag would replace "Is blocked" on the lock screen.
    if kind != "failed" and await _pending_prompts(session_id):
        return
    await _push_all(kind, session_id, project_id, prompt_kind=prompt_kind)


class PresenceBody(BaseModel):
    session_id: str
    visible: bool = True


@app.post("/api/presence")
async def presence(body: PresenceBody):
    """The open session tab says it is being looked at: no push for it while that holds (60 s)."""
    if body.visible:
        _push_gate.seen(body.session_id)
    else:
        _push_gate.unseen(body.session_id)
    return {}


# ---- MCP servers ---------------------------------------------------------
class McpServerBody(BaseModel):
    name: str
    transport: Literal["stdio", "http", "sse"] = "stdio"
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str | None = None
    auth: dict = Field(default_factory=lambda: {"type": "none"})
    trusted: bool = False
    pinned: list[str] = Field(default_factory=list)
    enabled: bool = True
    project_id: str = ""
    cwd: str = ""
    connect_timeout: float | None = None
    call_timeout: float | None = None
    # Write-only. A bearer server's token goes to the secret store; the saved config keeps only the
    # reference `McpManager._auth_headers` resolves. Omitted on an edit = keep the stored token.
    bearer_token: str | None = None


def _bearer_ref(name: str) -> str:
    return f"mcp:{name}:bearer"


async def _mcp_config_to_save(body: McpServerBody) -> dict:
    """The config as it is persisted: the token, if one came with it, is stored as a secret and
    replaced by its reference, so it is never written to settings or returned by the list route."""
    from glyph.mcp.secrets import SecretStore
    saved = body.model_dump(exclude={"bearer_token"})
    auth = dict(saved.get("auth") or {"type": "none"})
    if auth.get("type") == "bearer":
        auth["token_ref"] = auth.get("token_ref") or _bearer_ref(body.name)
        if body.bearer_token:
            await SecretStore(app.state.db).set(auth["token_ref"], body.bearer_token)
    saved["auth"] = auth
    return saved


async def _persist_mcp() -> None:
    await app.state.db.set_setting("llm_mcp_servers", json.dumps(LLM_SETTINGS["mcp_servers"]))


async def _persist_mcp_trust_overrides() -> None:
    await app.state.db.set_setting("llm_mcp_trust_overrides",
                                   json.dumps(LLM_SETTINGS["mcp_trust_overrides"]))


async def _persist_mcp_pin_overrides() -> None:
    await app.state.db.set_setting("llm_mcp_pin_overrides",
                                   json.dumps(LLM_SETTINGS["mcp_pin_overrides"]))


async def _reload_mcp() -> None:
    """Rebuild the global manager from LLM_SETTINGS['mcp_servers'] and reconnect (config changes
    take effect immediately). The old manager is shut down after the new one is up."""
    global mcp_manager, mcp_oauth
    from glyph.mcp.config import McpServerConfig
    from glyph.mcp.manager import McpManager
    from glyph.mcp.oauth import McpOAuthFlows
    from glyph.mcp.secrets import SecretStore
    cfgs = []
    for c in LLM_SETTINGS.get("mcp_servers", []):
        try:
            cfgs.append(McpServerConfig(**c))
        except Exception:
            pass
    cfgs.extend(await _godot_prov._provisioned_mcp_configs())
    old = mcp_manager
    mcp_oauth = McpOAuthFlows()
    mcp_manager = McpManager(
        cfgs, secrets=SecretStore(app.state.db),
        oauth_flows=mcp_oauth,
        callback_uri=f"http://localhost:{config.SERVER_PORT}/api/mcp/oauth/callback",
    )
    try:
        await mcp_manager.connect_all()
    except Exception:
        pass
    if old is not None:
        try:
            await old.shutdown()
        except Exception:
            pass


@app.get("/api/mcp/servers")
async def list_mcp_servers():
    from glyph.mcp.secrets import SecretStore
    status = {s["name"]: s for s in (mcp_manager.status() if mcp_manager else [])}
    out = []
    own = set()
    for c in LLM_SETTINGS.get("mcp_servers", []):
        st = status.get(c["name"], {})
        own.add(c["name"])
        auth = c.get("auth") or {}
        # Whether a token is on file, never the token — so an edit form can say "leave empty to keep".
        has_token = (auth.get("type") == "bearer" and bool(auth.get("token_ref"))
                     and bool(await SecretStore(app.state.db).get(auth["token_ref"])))
        out.append({**c, "provisioned": False, "state": st.get("state", "disabled"),
                    "tools": st.get("tools", 0), "error": st.get("error"), "has_token": has_token})
    # Provisioned servers are not in LLM_SETTINGS at all, so without this the panel would show
    # a Godot project's connection as simply absent.
    for cfg in await _godot_prov._provisioned_mcp_configs():
        if cfg.name in own:
            continue
        st = status.get(cfg.name, {})
        out.append({**cfg.model_dump(), "provisioned": True,
                    "state": st.get("state", "disabled"),
                    "tools": st.get("tools", 0), "error": st.get("error")})
    return out


@app.post("/api/mcp/servers")
async def add_mcp_server(body: McpServerBody):
    servers = [s for s in LLM_SETTINGS.get("mcp_servers", []) if s.get("name") != body.name]
    servers.append(await _mcp_config_to_save(body))
    LLM_SETTINGS["mcp_servers"] = servers
    await _persist_mcp()
    await _reload_mcp()
    return {"ok": True}


@app.put("/api/mcp/servers/{name}")
async def update_mcp_server(name: str, body: McpServerBody):
    saved = LLM_SETTINGS.get("mcp_servers", [])
    if any(s.get("name") == name for s in saved):
        replacement = await _mcp_config_to_save(body)
        LLM_SETTINGS["mcp_servers"] = [replacement if s.get("name") == name else s
                                       for s in saved]
        await _persist_mcp()
        await _reload_mcp()
        return {"ok": True}
    # Not in the user's own list — the only other place a name like this can come from is
    # provisioning (C2). A provisioned server is re-derived from the project on every reload, so
    # nothing about it is ours to overwrite except whether we trust it and which tools are
    # pinned — the two fields the panel's trust pill and pin buttons send here for a provisioned
    # row (the pin button sends the FULL updated list every time, same as the trust pill sends
    # the full booked-in state, so this always OVERWRITES rather than merges).
    if name in {c.name for c in await _godot_prov._provisioned_mcp_configs()}:
        LLM_SETTINGS.setdefault("mcp_trust_overrides", {})[name] = body.trusted
        LLM_SETTINGS.setdefault("mcp_pin_overrides", {})[name] = list(body.pinned)
        await _persist_mcp_trust_overrides()
        await _persist_mcp_pin_overrides()
        await _reload_mcp()
        return {"ok": True}
    return {"ok": True}


@app.delete("/api/mcp/servers/{name}")
async def delete_mcp_server(name: str):
    from glyph.mcp.secrets import SecretStore
    # A removed server's token goes with it — only the one this route stored under the server's own
    # name, since a hand-written token_ref may be shared with another server.
    if any(s.get("name") == name and (s.get("auth") or {}).get("token_ref") == _bearer_ref(name)
           for s in LLM_SETTINGS.get("mcp_servers", [])):
        await SecretStore(app.state.db).delete(_bearer_ref(name))
    LLM_SETTINGS["mcp_servers"] = [s for s in LLM_SETTINGS.get("mcp_servers", [])
                                   if s.get("name") != name]
    await _persist_mcp()
    await _reload_mcp()
    return {"ok": True}


@app.post("/api/mcp/import")
async def import_mcp(body: dict):
    from glyph.mcp.config import parse_mcp_json
    cfgs = parse_mcp_json(body)
    existing = {s.get("name") for s in LLM_SETTINGS.get("mcp_servers", [])}
    for c in cfgs:
        if c.name not in existing:
            LLM_SETTINGS["mcp_servers"].append(c.model_dump())
    await _persist_mcp()
    await _reload_mcp()
    return {"ok": True, "imported": [c.name for c in cfgs]}


@app.post("/api/mcp/servers/{name}/reconnect")
async def reconnect_mcp_server(name: str):
    if mcp_manager is None:
        return {"ok": False, "error": "no manager"}
    try:
        await mcp_manager.reconnect(name)
    except KeyError:
        return {"ok": False, "error": "unknown server"}
    return {"ok": True}


@app.post("/api/mcp/servers/{name}/connect")
async def connect_mcp_oauth(name: str):
    """Kick off an OAuth connection in the background; return the auth URL to open.

    The connect happens on the manager's own task; the SDK provider then calls
    the coordinator's ``redirect_handler`` with the authorization URL, which we
    poll for briefly and hand back to the frontend to open in a browser."""
    import asyncio
    if mcp_manager is None or mcp_oauth is None:
        return {"ok": False, "error": "no manager"}
    asyncio.create_task(mcp_manager.reconnect(name))
    for _ in range(100):
        url = mcp_oauth.get_url(name)
        if url:
            return {"ok": True, "auth_url": url}
        await asyncio.sleep(0.1)
    return {"ok": False, "error": "timed out starting OAuth"}


@app.get("/api/mcp/oauth/callback")
async def mcp_oauth_callback(code: str, state: str | None = None):
    """OAuth redirect target: resolve the waiting flow, then show a close-tab page."""
    from fastapi.responses import HTMLResponse
    if mcp_oauth is not None and state is not None:
        mcp_oauth.resolve(state, code)
    return HTMLResponse(
        "<!doctype html><html><body style='font-family:sans-serif;padding:2rem'>"
        "<h2>Glyph</h2><p>You can close this tab and return to Glyph.</p>"
        "</body></html>"
    )


@app.get("/api/mcp/servers/{name}/tools")
async def mcp_server_tools(name: str):
    return mcp_manager.list_tools(name) if mcp_manager else []


@app.get("/api/sessions/{session_id}/timeline")
async def get_timeline(session_id: str):
    """Full session history for rehydration: messages + tool events + notices + screenshot
    flags, time-ordered. The UI rebuilds the rich conversation view from this."""
    return await app.state.db.get_timeline(session_id)


@app.get("/api/sessions/{session_id}/live")
async def get_live(session_id: str):
    """The session as a screen joining it now must see it: the written timeline AND what the run
    has said since its last write (glyph/live.py), read under the lock the run's flush holds — so
    every event is in exactly one of the two. The live part's `seq` is the instant both describe;
    the socket carries on from there."""
    async with _live_view.lock(session_id):
        live = _live_view.snapshot(session_id)
        timeline = await app.state.db.get_timeline(session_id)
    return {"timeline": timeline, "live": live}


@app.get("/api/sessions/{session_id}/screenshots")
async def list_screenshots(session_id: str):
    """Every screenshot in the session, whoever took it — the gallery's own read, because the
    timeline no longer carries a sub-agent's tool rows."""
    return await app.state.db.list_screenshots(session_id)


@app.get("/api/sessions/{session_id}/screenshots/{tool_id}.png")
async def get_screenshot(session_id: str, tool_id: str):
    from fastapi.responses import FileResponse, Response
    from glyph.persistence.screenshots import screenshot_path
    p = screenshot_path(session_id, tool_id)
    if p is None:
        return Response(status_code=404)
    return FileResponse(str(p), media_type="image/png")


@app.post("/api/sessions/{session_id}/stop")
async def stop_session(session_id: str):
    if engine:
        engine.request_stop(session_id)
        # A plan's next round waiting in the queue is part of what is being stopped.
        await engine.drop_pending_plan(session_id)
    return {"ok": True}


class LeftRunningBody(BaseModel):
    action: Literal["stop", "keep"]


@app.post("/api/sessions/{session_id}/left-running/{message_id}")
async def answer_left_running(session_id: str, message_id: str, body: LeftRunningBody):
    """The person's answer to "this run left these programs running" — stop them, or keep them."""
    if not engine:
        return {"ok": False, "error": "engine not ready"}
    return await engine.stop_left_running(session_id, message_id, body.action)


@app.post("/api/sessions/{session_id}/undo")
async def undo_session(session_id: str):
    if not engine:
        return {"ok": False, "error": "engine not ready"}
    return await engine.undo_changes(session_id)


@app.get("/api/global-saved")
async def global_saved():
    saved = await app.state.db.get_settings()
    return {"tokens_in": int(saved.get("global_tokens_in", 0) or 0),
            "tokens_out": int(saved.get("global_tokens_out", 0) or 0)}


class TruncateBody(BaseModel):
    message_id: str


@app.post("/api/sessions/{session_id}/truncate")
async def truncate_session(session_id: str, body: TruncateBody):
    truncated = await app.state.db.truncate_session_from(session_id, body.message_id)
    if not truncated:
        return JSONResponse({"error": "Message not found in session"}, status_code=404)
    return {"ok": True}


@app.post("/api/sessions/{session_id}/branch")
async def branch_session(session_id: str, body: TruncateBody):
    src = await app.state.db.get_session(session_id)
    title = (src["title"] if src else "Session") + " (branch)"
    new_id = uuid.uuid4().hex
    branched = await app.state.db.branch_session(session_id, body.message_id, new_id, title)
    if not branched:
        return JSONResponse({"error": "Message not found in session"}, status_code=404)
    # The copy is the person's and listed (db.branch_session), so every sidebar must hear of it.
    await _broadcast_open_chat_added(new_id)
    return {"id": new_id}


@app.post("/api/sessions/{session_id}/compress")
async def compress_session_endpoint(session_id: str):
    from glyph.agent.compaction import compress_session

    util_model = LLM_SETTINGS.get("utility_model") or LLM_SETTINGS["model"]
    summary = await compress_session(app.state.db, session_id, build_llm(util_model))
    hub.broadcast({"type": "context_compressed", "session_id": session_id})
    return {"ok": True, "compressed": summary is not None}


# ---- delivering work done in a chat session --------------------------------------------------
# A Glyph project can be several repositories (its "parts"). Fixing something from the Improve
# panel gets Fix -> Open PR -> Merge; a chat session had nothing. The observable moment that
# drives it: a part on a branch that is NOT its default with commits AHEAD of it. See
# glyph/improve/deliver.py for the fact-gathering (`part_status`) and the push+PR (`deliver_part`).

def _session_began(session: dict) -> float | None:
    """When `session` was created, in unix seconds — `part_status`'s `since`. The column is
    SQLite's `datetime('now')`: UTC with no zone written. None when it cannot be read, which
    leaves `part_status` as it was rather than calling every branch someone else's."""
    from datetime import datetime, timezone
    try:
        return datetime.strptime(str(session.get("created_at") or ""), "%Y-%m-%d %H:%M:%S"
                                 ).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


@app.get("/api/sessions/{session_id}/delivery")
async def session_delivery(session_id: str):
    """What every part of this session's project actually has to deliver, read off disk. A part
    with nothing to deliver is reported as such — not omitted, and never shaped like a part whose
    git state Glyph could not read (`examined` says which happened)."""
    from glyph.improve.deliver import part_status
    session = await app.state.db.get_session(session_id)
    if not session:
        return {"ok": False, "error": "no such session"}
    project_id = session["project_id"]
    parts = await _devenv_parts(project_id)
    if not parts:
        return {"ok": False, "error": "no project directory"}
    # Only the repository THIS session worked in, and only when it is the most recently active
    # session there. Reporting every part of the project made any repo sitting on a branch appear
    # in EVERY session — including ones that had never touched it and ones that had done nothing —
    # so the chat announced "the fix is on <branch> in <repo>" about someone else's work. This is
    # the same attribution the Improve board uses: one repository's branch belongs to one session.
    mine = (session.get("working_dir") or "").strip()
    owner: dict[str, str] = {}
    # A session that never ran a tool did no work there: a brand-new empty session is the most
    # recently updated one in its folder, and owned the branch for exactly that reason.
    worked = await app.state.db.sessions_that_used_tools(project_id)
    for s_ in await app.state.db.list_sessions(project_id):   # most-recent-first
        wd = (s_.get("working_dir") or "").strip()
        if wd and wd not in owner and s_["id"] in worked:
            owner[wd] = s_["id"]
    mgr = _repo_manager()
    out = []
    for name, root in parts:
        repo = await _github_repo_for_project(project_id, root)
        status = await part_status(root, repo, run_command=_run_command, repo_manager=mgr,
                                   work_branch=await _work_branch(project_id),
                                   since=_session_began(session))
        # Only where there was something to deliver: a part that has nothing already carries the
        # true reason for that, and "belongs to another session" would be a less true one.
        if status["deliverable"] and (root != mine or owner.get(root) != session_id):
            # Reported, never omitted — "not mine to deliver" must not look like "nothing here".
            status = {**status, "deliverable": False,
                      "reason": "delivered from the session that did this work"}
        out.append({"part": name, "root_dir": root, **status})
    res: dict = {"ok": True, "parts": out}
    # The last order check rides along when there is one — read from its record, never run here.
    from glyph.tools.whole_system import order_record
    try:
        record = await order_record(project_id, parts, project_dir=project_dir(project_id))
    except Exception:                                   # noqa: BLE001 - never costs the delivery view
        record = None
    if record is not None:
        res["order"] = {"verdict": record.get("verdict", ""),
                        "deploy_plan": record.get("deploy_plan") or [],
                        "status": record.get("status", "stale")}
    return res


class DeliverBody(BaseModel):
    part: str
    open_issue: bool = False


@app.post("/api/sessions/{session_id}/deliver")
async def deliver_session(session_id: str, body: DeliverBody):
    """Push `body.part`'s branch and open a PR for it — the delivery path for work done in THIS
    chat session, not the Improve panel. Refuses rather than guesses: an unexamined part, a branch
    that already is the default, zero commits ahead, an uncommitted tree, or no registered GitHub
    repository each get their own error, because a user acts differently on each.

    Filing a GitHub issue first is opt-in via `open_issue` and OFF by default — a session carries
    no category the way an Improve proposal does, so there is no signal here to tell a
    security-shaped change apart from an ordinary one (see `_NEVER_PUBLIC`), and an automatic issue
    would be exactly the wrong default for that case."""
    from glyph.improve.deliver import part_status, deliver_part
    session = await app.state.db.get_session(session_id)
    if not session:
        return {"ok": False, "error": "no such session"}
    project_id = session["project_id"]
    parts = await _devenv_parts(project_id)
    root = next((r for n, r in parts if n == body.part), None)
    if root is None:
        return {"ok": False, "error": f"'{body.part}' does not name a repository of this project"}
    repo = await _github_repo_for_project(project_id, root)
    status = await part_status(root, repo, run_command=_run_command,
                               work_branch=await _work_branch(project_id))
    if not status["examined"]:
        return {"ok": False, "error": status["reason"]}
    if status["branch"] == status["default_branch"]:
        return {"ok": False, "error": f"'{body.part}' is on its default branch "
                                      f"(`{status['default_branch']}`) — nothing to deliver"}
    if status["ahead"] == 0:
        return {"ok": False, "error": f"'{body.part}' has no commits ahead of "
                                      f"`{status['default_branch']}` — nothing to deliver"}
    if status["dirty"]:
        return {"ok": False, "error": f"'{body.part}' has uncommitted changes — "
                                      "commit or stash them before delivering"}
    if repo is None:
        return {"ok": False, "error": f"'{body.part}' has no GitHub repository registered — "
                                      "nothing to push to"}
    title = session.get("title") or "chat session"
    # A session's work goes where this project's work goes: the working line when one is nominated,
    # the default branch otherwise. Every other PR path reads the line; this one handed the default
    # branch straight through, so a session delivered on a line project proposed a release to
    # production instead of a change to the line being tested.
    res = await deliver_part(_repo_manager(), repo, status["branch"],
                             (await _work_branch(project_id)) or status["default_branch"],
                             title, session_id, open_issue=body.open_issue)
    # Two paths open a PR, and only one of them used to write back. `open_proposal_pr` records the
    # URL on the proposal; this one left it untouched — so a PR really existed on GitHub while its
    # proposal still read `delivered` with no URL, and `merge_proposal_pr` refused with "this
    # proposal has no open PR to merge". The user had a PR Glyph had made and no way to merge it.
    # A fix session carries the proposal it is fixing, so the link was already there.
    pid = str(session.get("proposal_id") or "")
    if res.get("ok") and res.get("pr_url") and pid:
        try:
            from glyph.knowledge.improve import ProposalStore
            store = ProposalStore(project_dir(project_id))
            loaded = store.load()
            target = next((x for x in loaded if x.id == pid), None)
            if target is not None:
                target.source = {**(target.source or {}), "pr_url": res["pr_url"]}
                target.status = "pr_open"
                store.save(loaded)
        except Exception:            # the PR is open either way — never turn that into a failure
            pass
    return res


#: How many sessions one call to `project_session_tasks` examines — each check is a git subprocess
#: in that session's repository, so a project with hundreds of sessions can't turn one Improve-tab
#: load into hundreds of subprocess calls. Mirrors `_AUTO_CAP` / `MAX_PARTS_PER_REFRESH`: the bound
#: itself is legitimate, but it must never be silent (see `truncated` in the response below).
_SESSION_TASK_CAP = 25


def _session_task_root(working_dir: str, parts: list[tuple[str, str]]) -> tuple[str, str]:
    """Which of `parts` (this project's repositories, as `_devenv_parts` returns them) a session's
    `working_dir` names — an exact match, since that is what a session's working_dir actually holds
    once set through the part picker (`selectPart` in ConversationPane.tsx sets it to the part's own
    root_dir verbatim). Falls back to the sole part when the project has exactly one and the session
    never set a working_dir (the common single-repo case, predating multi-part projects).

    Anything else — an unset working_dir on a multi-part project, or one naming neither part — comes
    back as ("", "") rather than guess which repository a session's work landed in: a wrong guess
    would misattribute the work to the wrong repository, and there's no way to know from here."""
    wd = working_dir or ""
    if wd:
        target = os.path.realpath(wd)
        for name, root in parts:
            if root and os.path.realpath(root) == target:
                return root, name
        return "", ""
    if len(parts) == 1:
        return parts[0][1], parts[0][0]
    return "", ""


@app.get("/api/projects/{project_id}/improve/session-tasks")
async def project_session_tasks(project_id: str):
    """Sessions in this project that have committed, undelivered work waiting — the Improve tab's
    OTHER source of tasks: not found by a scan, but ASKED FOR in a chat session. A session counts
    only when `part_status` (glyph/improve/deliver.py) reads deliverable work off disk for it — a
    fact, not a reading of the transcript. Most sessions are questions, reviews and exploration;
    they never appear here.

    Bounded to the `_SESSION_TASK_CAP` most recently active sessions — `list_sessions` already
    orders that way. `truncated` says so explicitly whenever the project has more: a capped result
    that LOOKS complete reads as 'nothing else is waiting', the exact silent-truncation mistake this
    codebase already paid for once (the integration scan's `dropped_cap`)."""
    from glyph.improve.deliver import part_status
    sessions = await app.state.db.list_sessions(project_id)
    total = len(sessions)
    candidates = sessions[:_SESSION_TASK_CAP]
    parts = await _devenv_parts(project_id)
    mgr = _repo_manager()
    # One task per REPOSITORY, not per session. `part_status` describes a repository — its current
    # branch and that branch's PR — so asking it once per session gave every session sharing a
    # working directory the identical answer. Eight sessions in one repo showed the same branch and
    # the same PR eight times, so a single approved npm-audit PR made the whole list read
    # "PR opened" for work that had never been delivered.
    #
    # A repository on a branch with commits is ONE piece of work — one branch, one PR — however many
    # sessions contributed. It is attributed to the most recently active session working there,
    # which `list_sessions`' ordering gives us for free, and each repository is examined once.
    tasks = []
    seen_roots: set[str] = set()
    # Only a session that ran a tool can own a repository's work — see `session_delivery`.
    worked = await app.state.db.sessions_that_used_tools(project_id)
    for s in candidates:
        if s["id"] not in worked:
            continue
        root, part_name = _session_task_root(s.get("working_dir") or "", parts)
        if not root or root in seen_roots:
            continue
        seen_roots.add(root)
        repo = await _github_repo_for_project(project_id, root)
        status = await part_status(root, repo, run_command=_run_command, repo_manager=mgr,
                                   work_branch=await _work_branch(project_id),
                                   since=_session_began(s))
        if not status["deliverable"]:
            continue
        tasks.append({"session_id": s["id"], "title": s.get("title") or "", "part": part_name,
                      "root_dir": root, "branch": status["branch"],
                      "default_branch": status["default_branch"], "pr": status["pr"]})
    return {"ok": True, "tasks": tasks, "examined": len(candidates), "total_sessions": total,
            "truncated": total > len(candidates)}


@app.post("/api/sessions/{session_id}/tasks")
async def enqueue_task(session_id: str, body: TaskCreate):
    session = await app.state.db.get_session(session_id)
    if not session:
        return {"ok": False, "error": "no such session"}
    # Working in a chat means it is open: a done one comes back, and a Glyph chat the person talks
    # to before it ever waited on them enters the list. Here, in the person's send, and NOT in
    # `engine.enqueue`: Glyph queues runs into existing chats itself (recovered interjections,
    # continuations, improve retries), and those must not bring a done chat back.
    if session.get("done_at") or not session.get("listed_at"):
        await _reopen_chat(session_id)
    # `user_said`, not `enqueue`: typing into a session whose run is going used to append a queue
    # item behind the run, so on a multi-day build the reply arrived days later. It now reaches the
    # running conversation instead — a plan's coordinator or an ordinary run's next step. An idle
    # session is unchanged — an ordinary request is still work.
    answered = await engine.user_said(
        session_id, session["project_id"], body.text, think=body.think,
        deep_research=body.deep_research, depth=body.depth,
        area_id=body.area_id, verify=body.verify, force_skill=body.force_skill,
        attachments=body.attachments,
        reasoning_effort=effort_from_task(body.think, body.reasoning_effort))
    return {"ok": True, "answered_during_run": answered}


@app.post("/api/sessions/{session_id}/attachments")
async def upload_attachment(session_id: str, file: UploadFile = File(...)):
    """Store an ephemeral message attachment: a doc is extracted to text, an image is
    kept as bytes for a vision model. NOT kept with the project."""
    if not await app.state.db.get_session(session_id):
        return {"ok": False, "error": "no such session"}
    from glyph.documents.attachments import save_attachment
    return save_attachment(session_id, file.filename, await file.read())


class AutoApprove(BaseModel):
    enabled: bool


@app.post("/api/sessions/{session_id}/tasks/{node_id}/decompose")
async def decompose_task_node(session_id: str, node_id: str):
    if not engine:
        return {"ok": False, "error": "engine not ready"}
    return await engine.decompose_node(session_id, node_id)


@app.post("/api/sessions/{session_id}/auto-approve")
async def set_auto_approve(session_id: str, body: AutoApprove):
    await app.state.engine.set_auto_approve(session_id, body.enabled)
    return {"ok": True, "auto_approve": body.enabled}


class PlanModeBody(BaseModel):
    enabled: bool


@app.post("/api/sessions/{session_id}/plan-mode")
async def set_plan_mode(session_id: str, body: PlanModeBody):
    await app.state.db.set_plan_mode(session_id, body.enabled)
    return {"ok": True, "plan_mode": body.enabled}


# ---- knowledge (per project) ---------------------------------------------
class SkillRef(BaseModel):
    name: str
    tier: str
    project_id: str = DEFAULT_PROJECT


class MemoryRef(BaseModel):
    fact: str
    tier: str
    project_id: str = DEFAULT_PROJECT


class ToolToggle(BaseModel):
    project_id: str = DEFAULT_PROJECT
    name: str
    enabled: bool


@app.get("/api/tools")
async def list_tools(project_id: str = DEFAULT_PROJECT):
    from glyph.builtin import builtin_tools
    disabled = (await app.state.db.get_disabled(project_id))["tool"]
    core = [("shell", "Run shell commands.", "local", True),
            ("browser", "Control a web browser.", "local", False),
            ("search", "Search the web (SearXNG).", "local", False),
            ("remember", "Save a durable rule.", "local", False),
            ("learn", "Save a reusable skill you discovered.", "local", False),
            ("checklist", "Keep a to-do list for the task at hand.", "local", False)]
    out = [{"name": n, "description": d, "category": c, "dangerous": dg,
            "enabled": n not in disabled} for (n, d, c, dg) in core]
    for meta, _f in builtin_tools():
        out.append({"name": meta.name, "description": meta.description,
                    "category": meta.category, "dangerous": meta.dangerous,
                    "enabled": meta.name not in disabled})
    return out


@app.patch("/api/tools")
async def toggle_tool(body: ToolToggle):
    await app.state.db.set_toggle(body.project_id, "tool", body.name, body.enabled)
    return {"ok": True}


@app.get("/api/knowledge")
async def get_knowledge(project_id: str = DEFAULT_PROJECT):
    store = project_store(project_id)
    db = getattr(app.state, "db", None)
    try:
        disabled = (await db.get_disabled(project_id))["skill"] if db else set()
    except Exception:
        disabled = set()
    skills = []
    for s in store.list_skills():
        d = s.model_dump()
        d["source"] = "builtin" if s.tier == "builtin" else "learned"
        d["enabled"] = s.name not in disabled
        skills.append(d)
    return {"skills": skills, "memory": store.read_memory(),
            "memory_enabled": store.project_memory_enabled}


class SkillSave(BaseModel):
    name: str
    description: str = ""
    body: str
    tier: str
    project_id: str = DEFAULT_PROJECT


class MemoryEdit(BaseModel):
    old_fact: str
    new_fact: str
    tier: str
    project_id: str = DEFAULT_PROJECT


@app.put("/api/skills")
async def save_skill(body: SkillSave):
    from glyph.knowledge.models import Skill

    project_store(body.project_id).save_skill(
        Skill(name=body.name, description=body.description, body=body.body, tier=body.tier)
    )
    return {"ok": True}


@app.put("/api/memory")
async def edit_memory(body: MemoryEdit):
    store = project_store(body.project_id)
    store.delete_memory(body.old_fact, body.tier)
    store.append_memory(body.new_fact, body.tier, by_person=True)   # allowed while memory is off
    return {"ok": True}


@app.patch("/api/skills")
async def toggle_skill(body: ToolToggle):
    await app.state.db.set_toggle(body.project_id, "skill", body.name, body.enabled)
    return {"ok": True}


@app.delete("/api/skills")
async def delete_skill(ref: SkillRef):
    if ref.tier == "builtin":
        return {"ok": False, "error": "built-in skills cannot be deleted (disable instead)"}
    project_store(ref.project_id).delete_skill(ref.name, ref.tier)
    return {"ok": True}


@app.get("/api/skills/archived")
async def list_archived_skills(project_id: str = DEFAULT_PROJECT):
    skills = [s.model_dump() for s in project_store(project_id).list_archived_skills()]
    return {"skills": skills}


class SkillRestore(BaseModel):
    name: str
    tier: str
    project_id: str = DEFAULT_PROJECT


@app.post("/api/skills/restore")
async def restore_skill(body: SkillRestore):
    ok = project_store(body.project_id).restore_skill(body.name, body.tier)
    return {"ok": ok}


@app.delete("/api/memory")
async def delete_memory(ref: MemoryRef):
    project_store(ref.project_id).delete_memory(ref.fact, ref.tier)
    return {"ok": True}


# ---- settings -------------------------------------------------------------
class Category(BaseModel):
    name: str
    model: str


class ModelServerRow(BaseModel):
    id: str = ""
    name: str = ""
    base_url: str = ""
    #: None = keep the stored key. GET never sends keys back, so the screen cannot either.
    api_key: str | None = None
    parallel: int = model_servers.DEFAULT_PARALLEL
    #: Optional per-model slot overrides (`{model_id: 1..16}`). None = keep stored overrides.
    model_parallel: dict[str, int | None] | None = None

    def row(self) -> dict:
        d = self.model_dump()
        if self.model_parallel is None:
            d.pop("model_parallel", None)
        return d


class SettingsBody(BaseModel):
    base_url: str
    model: str
    #: The primary's key. None (left out) or the mask GET showed = keep it; "" clears it.
    api_key: str | None = None
    #: None = leave the servers alone, apart from the primary following `base_url`/`api_key` — what
    #: an older client (the CLI, the TUI, the desktop app) sends, since it knows only those two.
    model_servers: list[ModelServerRow] | None = None
    #: The `model_servers_version` GET showed with the list this save was edited from. Sent, and the
    #: stored list changed since (the CLI's `/servers`, another tab), the save is refused whole —
    #: writing the stale list back would drop a server or undo an address or key. None = unchecked.
    model_servers_version: str | None = None
    utility_model: str = ""
    execution_model: str = ""
    worker_reasoning_effort: str | None = None
    role_reasoning_effort: dict[str, str] | None = None
    decomposition_model: str = ""
    verification_model: str = ""
    escalation_model: str = ""
    single_model: bool = False
    categories: list[Category] = []
    approve_risky: bool = False
    browser_vision: bool = False
    searxng_url: str = "http://localhost:8888"
    #: None = leave it alone: a client that predates these fields must not reset them.
    search_provider: Literal["browser", "searxng", "brave"] | None = None
    search_browser_url: str | None = None
    #: The masked value GET returns (`_KEY_MASK`) also means "keep the stored key"; "" clears it.
    brave_api_key: str | None = None
    # None = a client older than image/video: the stored value is kept.
    image_gen_enabled: bool | None = None
    video_gen_enabled: bool | None = None
    # None = a client older than these fields: keep the stored values.
    godot_backend: Literal["both", "fennara", "cli"] | None = None
    godot_editor_autorestart: bool | None = None
    workspace: str = ""
    model_routing: bool = True
    self_improve: bool = True
    verify_before_done: bool = False
    skill_archive_days: int = 7
    max_steps: int = 0
    auto_decompose: bool = True
    stop_containers_on_quit: bool = False
    loop_nudge: int = 3
    loop_stop: int = 5
    # Appearance. The theme id is not constrained here — the frontend's own registry decides what a
    # known id is and falls back to the default for anything else (spec §1.2); motion IS constrained
    # because an unknown level has no fallback downstream.
    ui_theme: str = "tokyo-night"
    ui_motion: Literal["full", "reduced", "off"] = "full"


_SECRET_KEYS = ("github_bot_token", "auth_password_hash", "github_apps")


#: Search-browser starts scheduled by a settings save. Held here so a running start (a first one
#: builds an image for minutes) cannot be garbage-collected; each removes itself when done.
_SEARCH_BROWSER_STARTS: set = set()


def _start_search_browser_now() -> None:
    """Bring the search browser up in the background — the same best-effort call the lifespan makes,
    for a person who has just chosen it, so choosing it does not wait for Glyph's next restart."""
    async def _go():
        from glyph.search import container
        try:
            status = await container.ensure_search_browser(
                provider="browser", url=LLM_SETTINGS.get("search_browser_url") or None)
        except Exception as exc:          # best-effort, like the lifespan's
            status = f"error ({type(exc).__name__})"
        print(f"Glyph: search browser start (chosen in Settings) → {status}")
    task = asyncio.create_task(_go())
    _SEARCH_BROWSER_STARTS.add(task)
    task.add_done_callback(_SEARCH_BROWSER_STARTS.discard)


async def _save_search_settings(db, body: "SettingsBody") -> None:
    """The search fields of a settings save — each only when the client sent it."""
    was = LLM_SETTINGS.get("search_provider")
    changes = {}
    if body.search_provider is not None:
        changes["search_provider"] = body.search_provider
    if body.search_browser_url is not None:
        changes["search_browser_url"] = body.search_browser_url.strip()
    if body.brave_api_key is not None:
        changes["brave_api_key"] = _unmasked(body.brave_api_key, LLM_SETTINGS.get("brave_api_key"))
    for key, value in changes.items():
        LLM_SETTINGS[key] = value
        await db.set_setting(f"llm_{key}", value)
    if changes.get("search_provider") == "browser" and was != "browser":
        _start_search_browser_now()


@app.get("/api/settings")
async def get_settings():
    safe = {k: v for k, v in LLM_SETTINGS.items() if k not in _SECRET_KEYS}
    # No key is ever sent back (glyph.key_mask): the servers' and the top-level one — the primary's,
    # which older clients round-trip — show the mask and a flag, and a save that sends the mask
    # back keeps the key.
    safe["model_servers"] = model_servers.public_rows(model_servers.servers_from_settings(LLM_SETTINGS))
    safe["model_servers_version"] = model_servers.servers_version(
        model_servers.servers_from_settings(LLM_SETTINGS))
    safe["api_key_set"] = bool(LLM_SETTINGS.get("api_key"))
    safe["api_key"] = _masked(LLM_SETTINGS.get("api_key"))
    _model = model_servers.plain(LLM_SETTINGS.get("model", ""))
    # What the provider says RIGHT NOW, and any ceiling learned from an old rejection. Shown side
    # by side because the number that matters is the one actually in force, and the case that cost
    # a whole review was a ceiling nobody could see: a 262144 load served at 8192, with the
    # Settings field showing 8192 as if the user had chosen it.
    safe["learned_context"] = int(_ctx_learned.get(_model) or 0)
    safe["loaded_context"] = 0
    # What each think level measured on this model ({} until it is measured): the dial says what a
    # level does on THIS model, not what the names suggest (glyph/agent/effort_calibration.py).
    safe["effort_levels"] = {}
    safe["effort_options"] = []
    if _model:
        try:
            from glyph.agent import effort_calibration
            _server, _plain = await _model_server(LLM_SETTINGS.get("model", ""))
            _adv = model_servers.reasoning_efforts_for(_server.base_url, _plain)
            if _adv:
                safe["effort_options"] = _adv
            else:
                safe["effort_levels"] = effort_calibration.describe(_server.base_url, _plain)
        except Exception:
            pass          # the settings screen must open whatever the measurement file holds
    if _model:
        try:
            from glyph.agent.context_detect import probe
            _server, _ = await _model_server(LLM_SETTINGS.get("model", ""))
            _n, _observed = await probe(_server.base_url, _model, timeout=3.0, attempts=1,
                                        api_key=_server.api_key)
            if _n and _observed:
                safe["loaded_context"] = int(_n)
        except Exception:
            pass          # the settings screen must open whether or not the provider is up
    safe["github_bot_token_set"] = bool(LLM_SETTINGS.get("github_bot_token"))
    safe["github_apps_set"] = bool(LLM_SETTINGS.get("github_apps"))
    # Brave's key is never sent back: a mask stands in for it, and saving the mask keeps it.
    safe["brave_api_key_set"] = bool(LLM_SETTINGS.get("brave_api_key"))
    safe["brave_api_key"] = _masked(LLM_SETTINGS.get("brave_api_key"))
    for _n, _section in plugin_packages.sections():
        _section.expose(safe, LLM_SETTINGS)
    return {**safe, "presets": PROVIDER_PRESETS}


# The themes are one source: a JSON file each in frontend/src/themes (spec §1.2), read from the repo
# path — the same files the web builds from and the CLI reads. Read on each save (six small files),
# so a theme added in development is known without a restart.
_THEMES_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
                           "frontend", "src", "themes")
_THEME_ID_SHAPE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_MOTION_LEVELS = ("full", "reduced", "off")


def _theme_ids() -> set[str]:
    """Every theme id the frontend ships, or an empty set where the theme files are not on disk
    (an install without the frontend source) — the caller then checks only the id's shape."""
    ids: set[str] = set()
    try:
        names = os.listdir(_THEMES_DIR)
    except OSError:
        return ids
    for name in names:
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(_THEMES_DIR, name), encoding="utf-8") as fh:
                theme_id = json.load(fh).get("id")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(theme_id, str) and theme_id:
            ids.add(theme_id)
    return ids


class AppearanceBody(BaseModel):
    # Plain strings, validated in the handler: an unknown value is a 400 with a reason, not a 422.
    ui_theme: str | None = None
    ui_motion: str | None = None


@app.put("/api/settings/appearance")
async def put_appearance(body: AppearanceBody):
    """Theme and motion, saved the moment they are picked in Settings — and nothing else: no model
    listing or warnings, no model refresh, no status check, none of what `put_settings` does for a
    connection change. All or nothing: one unknown value and neither is saved."""
    changes: dict[str, str] = {}
    if body.ui_theme is not None:
        known = _theme_ids()
        ok = body.ui_theme in known if known else bool(_THEME_ID_SHAPE.match(body.ui_theme))
        if not ok:
            return JSONResponse({"ok": False, "error": f"unknown theme: {body.ui_theme!r}"}, status_code=400)
        changes["ui_theme"] = body.ui_theme
    if body.ui_motion is not None:
        if body.ui_motion not in _MOTION_LEVELS:
            return JSONResponse({"ok": False, "error": f"unknown motion level: {body.ui_motion!r} "
                                 f"(one of {', '.join(_MOTION_LEVELS)})"}, status_code=400)
        changes["ui_motion"] = body.ui_motion
    db = app.state.db
    for key, value in changes.items():
        LLM_SETTINGS[key] = value
        await db.set_setting(f"llm_{key}", value)
    return {"ok": True, "ui_theme": LLM_SETTINGS.get("ui_theme"), "ui_motion": LLM_SETTINGS.get("ui_motion")}


# A plugin package's routes (glyph/plugins/<name>/routes.py), in declaration order — here, where
# the first package's routes were defined before it became one, so the route order is unchanged.
for _router in plugin_packages.routers():
    app.include_router(_router)


#: The six model roles, as settings fields. `model` is the main model (the Orchestrator); the other
#: five may be "" — inherit the main model.
ROLE_MODEL_FIELDS = ("model", "utility_model", "execution_model", "decomposition_model",
                     "verification_model", "escalation_model")


async def _save_role_models(db, models: dict[str, str]) -> None:
    """What a settings save does when it sets role models — the ONE place, called by the full
    `PUT /api/settings` (every role) and by `PUT /api/settings/roles` (one), so the two cannot drift.

    Clients are built per run from LLM_SETTINGS (build_llm) and every limiter reads the live
    servers (model_servers.limiter_for), so there is no client to rebuild: what a model change
    needs is the live value, the stored row, the engine's config mirror of the execution model, and
    — for the main model — the context windows re-detected: a ceiling learned from an old rejection
    of it forgotten, the engine's in-process mirror of it dropped, and every cached probe cleared.

    The in-memory values are all set before the first await, so no request sees half of them."""
    main_changed = "model" in models and models["model"] != LLM_SETTINGS.get("model")
    for field, value in models.items():
        LLM_SETTINGS[field] = value
    if "execution_model" in models:
        config.EXECUTION_MODEL = models["execution_model"]  # agent/run_models reads it as the fallback
    for field, value in models.items():
        await db.set_setting(f"llm_{field}", value)
    if main_changed:
        # Choosing a main model clears any ceiling learned from an old rejection of it, so its window
        # is detected afresh. Only a CHANGE does: every Settings section saves the main model as it
        # is, and the learned window is the one protection left against a server that advertises its
        # architecture's ceiling. It clears the engine's in-process mirror too: clearing only the
        # stored copy leaves the running process on the old number until a restart.
        await _forget_learned_window(models["model"])
        _eng = getattr(app.state, "engine", None)
        if _eng is not None:
            getattr(_eng, "_ctx_override", {}).pop(models["model"], None)
    _ctx_cache.clear()  # re-detect context window after a provider/model change


class RoleModelBody(BaseModel):
    role: str
    model: str


@app.put("/api/settings/roles")
async def put_role_model(body: RoleModelBody):
    """One role's model, and nothing else — for a client that changes one field (the inline CLI's
    `/model <role>`). The full save also moves the servers and their keys, search, image generation
    and the Godot backend; this touches none of them and never sees a key.

    `model` is "" (inherit the main model; not for the main model itself, which has nothing to
    inherit), a `"<server id>::<model>"` whose server is configured, or an unqualified id — what
    Settings stores for the primary's models, and what the full save accepts for any role."""
    role, model = body.role, body.model.strip()
    if role not in ROLE_MODEL_FIELDS:
        return JSONResponse({"ok": False, "error": f"Unknown role {role!r} — one of "
                             + ", ".join(ROLE_MODEL_FIELDS)}, status_code=400)
    if not model and role == "model":
        return JSONResponse({"ok": False, "error": "The main model cannot inherit — name one"},
                            status_code=400)
    sid, _ = model_servers.split_ref(model)
    if sid is None and model_servers.SEPARATOR in model:
        # `gone::`, `::x`: a server or a model is missing — neither qualified nor a model id
        return JSONResponse({"ok": False, "error": f"Not a model reference: {model!r} — "
                             "<server id>::<model>, or a model id"}, status_code=400)
    if sid is not None and sid not in {s.id for s in model_servers.servers_from_settings(LLM_SETTINGS)}:
        return JSONResponse({"ok": False, "error": f"No model server {sid!r}"}, status_code=400)
    await _save_role_models(app.state.db, {role: model})
    return {"ok": True, "role": role, "model": model}


def _servers_in_memory(servers: list[model_servers.ModelServer]) -> None:
    """The servers into the live settings — the primary's address and key are the top-level
    `base_url`/`api_key` every older reader uses. Synchronous: a caller runs it before its first
    await, so no request sees half a save. Shared by the full `PUT /api/settings` and the narrow
    server routes, so the two cannot drift."""
    LLM_SETTINGS.update(base_url=servers[0].base_url, api_key=servers[0].api_key,
                        model_servers=model_servers.stored_rows(servers))


async def _store_servers(db, servers: list[model_servers.ModelServer]) -> None:
    """The servers into the database, as the full save writes them: a key from GLYPH_API_KEYS stays
    in memory and is stored as "" (`persistable`). Then the queue workers are woken — the main
    server's `parallel` bounds how many projects run at once, read only when a worker wakes — and
    the context windows re-detected on the servers as they are now."""
    await db.set_setting("llm_base_url", servers[0].base_url)
    _stored = model_servers.persistable(servers)
    await db.set_setting("llm_api_key", _stored[0].api_key)
    await db.set_setting("llm_model_servers", json.dumps(model_servers.stored_rows(_stored)))
    await _settings_changed()
    _ctx_cache.clear()


#: The six role fields, as a save's warnings name them.
ROLE_LABELS = (("Main model", "model"), ("Utility model", "utility_model"),
               ("Execution model", "execution_model"),
               ("Decomposition model", "decomposition_model"),
               ("Verification model", "verification_model"),
               ("Escalation model", "escalation_model"))


def removed_server_warnings(servers: list[model_servers.ModelServer],
                            roles: dict[str, str]) -> list[str]:
    """A role (label → reference) qualified with a server id that is no longer among `servers` runs
    on the primary (model_servers.resolve logs it): said on the save that removed the server —
    whether or not any server can be listed right now, since this needs no listing."""
    ids = {s.id for s in servers}
    out = []
    for label, name in roles.items():
        sid, _ = model_servers.split_ref(name or "")
        if sid is not None and sid not in ids:
            out.append(f"{label} uses a server that was removed — it will run on the primary")
    return out


async def _settings_changed() -> None:
    """Tell the engine a setting it reads live changed (the main server's `parallel`). Best effort:
    a save must never fail because the engine could not be poked."""
    eng = getattr(app.state, "engine", None)
    wake = getattr(eng, "wake", None)
    if wake is not None:
        try:
            await wake()
        except Exception:
            import traceback
            traceback.print_exc()


@app.put("/api/settings")
async def put_settings(body: SettingsBody):
    from glyph.agent.effort import normalize_effort
    # A page that loaded the servers before they changed elsewhere would write its stale list back:
    # refused before anything is touched, so nothing of this save lands and no key can be lost.
    if body.model_servers_version is not None and body.model_servers_version != \
            model_servers.servers_version(model_servers.servers_from_settings(LLM_SETTINGS)):
        return JSONResponse({"ok": False, "error": "Servers changed elsewhere — reload"},
                            status_code=409)
    categories = [c.model_dump() for c in body.categories]
    # The servers. A body with them (the Settings screen) decides them, keeping each stored key it
    # did not send; a body without them (an older client) moves only the primary. Either way the
    # primary's address and key are what `base_url`/`api_key` hold afterwards.
    #
    # WHO KEEPS A STORED KEY. A key the client did not send back (missing, or the mask) is kept only
    # by its owner's saved edit of the same thing: a server row that keeps its id — even one whose
    # address moved (model_servers.normalize); the older client's save of `base_url`/`api_key`, which
    # moves the primary. Never by a request's address (`_real_key` substitutes a key only for an
    # address that exactly equals a configured server's) and never by a row's position or name.
    _previous = model_servers.servers_from_settings(LLM_SETTINGS)
    if body.model_servers:
        _servers = model_servers.normalize([r.row() for r in body.model_servers], _previous)
        # A client that spreads GET's body back and changes the top-level address or key (onboarding,
        # the Settings store) sends the primary row exactly as it got it. When that row is what was
        # stored, the changed top-level field is what the person meant; a row the client DID edit wins.
        _p, _row = _previous[0], _servers[0]
        if (_row.id, _row.base_url, _row.api_key) == (_p.id, _p.base_url, _p.api_key):
            _servers[0] = model_servers.ModelServer(_row.id, _row.name, body.base_url.strip() or _p.base_url,
                                                    _unmasked(body.api_key, _p.api_key), _row.parallel)
    else:
        _p = _previous[0]
        _servers = [model_servers.ModelServer(_p.id, _p.name, body.base_url,
                                              _unmasked(body.api_key, _p.api_key), _p.parallel),
                    *_previous[1:]]
    _primary = _servers[0]
    _servers_in_memory(_servers)
    # The list this save wrote, as the page now knows it: its next save is checked against this.
    _written_version = model_servers.servers_version(_servers)
    if body.role_reasoning_effort is not None:
        from glyph.agent.effort import normalize_role_efforts
        _role_eff = normalize_role_efforts(body.role_reasoning_effort)
        LLM_SETTINGS["role_reasoning_effort"] = _role_eff
        LLM_SETTINGS["worker_reasoning_effort"] = _role_eff.get("execution", "")
    elif body.worker_reasoning_effort is not None:
        _we = normalize_effort(body.worker_reasoning_effort)
        LLM_SETTINGS["worker_reasoning_effort"] = _we
        _cur = dict(LLM_SETTINGS.get("role_reasoning_effort") or {})
        if _we:
            _cur["execution"] = _we
        else:
            _cur.pop("execution", None)
        LLM_SETTINGS["role_reasoning_effort"] = _cur
    LLM_SETTINGS.update(single_model=body.single_model,
                        categories=categories, approve_risky=body.approve_risky,
                        browser_vision=body.browser_vision, searxng_url=body.searxng_url,
                        workspace=(body.workspace or config.DEFAULT_WORKSPACE),
                        model_routing=body.model_routing,
                        self_improve=body.self_improve,
                        verify_before_done=body.verify_before_done,
                        skill_archive_days=body.skill_archive_days,
                        max_steps=body.max_steps,
                        auto_decompose=body.auto_decompose,
                        stop_containers_on_quit=body.stop_containers_on_quit,
                        loop_nudge=body.loop_nudge,
                        loop_stop=body.loop_stop,
                        ui_theme=body.ui_theme,
                        ui_motion=body.ui_motion)
    # A plugin package's keys, in memory before the first await like every key above; each
    # returns what its persist step needs to know about the value it replaced.
    _section_memos = {_n: _s.apply(body, LLM_SETTINGS) for _n, _s in plugin_packages.sections()}
    db = app.state.db
    # The six role models (LLM_SETTINGS, their rows, config.EXECUTION_MODEL, the main model's
    # windows) — the same helper PUT /api/settings/roles uses. It sets them in memory before its
    # first await, so no request sees the new servers with the old models.
    await _save_role_models(db, {"model": body.model, "utility_model": body.utility_model,
                                 "execution_model": body.execution_model,
                                 "decomposition_model": body.decomposition_model,
                                 "verification_model": body.verification_model,
                                 "escalation_model": body.escalation_model})
    # The servers' rows (a key from GLYPH_API_KEYS stored as ""), then the queue workers woken: the
    # main server's `parallel` bounds how many projects run at once, read only when a worker wakes.
    await _store_servers(db, _servers)
    await db.set_setting("llm_single_model", "1" if body.single_model else "0")
    if body.role_reasoning_effort is not None or body.worker_reasoning_effort is not None:
        await db.set_setting("llm_role_reasoning_effort", json.dumps(LLM_SETTINGS.get("role_reasoning_effort") or {}))
        await db.set_setting("llm_worker_reasoning_effort", LLM_SETTINGS.get("worker_reasoning_effort", ""))
    await db.set_setting("llm_categories", json.dumps(categories))
    await db.set_setting("llm_approve_risky", "1" if body.approve_risky else "0")
    await db.set_setting("llm_browser_vision", "1" if body.browser_vision else "0")
    await db.set_setting("llm_searxng_url", body.searxng_url)
    await _save_search_settings(db, body)
    for _n, _section in plugin_packages.sections():
        if _section.persist is not None:
            await _section.persist(db, body, LLM_SETTINGS, _section_memos[_n])
    # (The main model's learned ceiling and the engine's mirror of it were cleared by
    # _save_role_models above.)
    await db.set_setting("llm_workspace", body.workspace or config.DEFAULT_WORKSPACE)
    # A package's side effects of the save (the Godot backend's MCP reload), here — where the reload
    # ran before it moved into its package — after the image keys, the context pin and the workspace.
    for _n, _section in plugin_packages.sections():
        if _section.after_save is not None:
            await _section.after_save(db, body, LLM_SETTINGS, _section_memos[_n])
    await db.set_setting("llm_model_routing", "1" if body.model_routing else "0")
    await db.set_setting("llm_self_improve", "1" if body.self_improve else "0")
    await db.set_setting("llm_verify_before_done", "1" if body.verify_before_done else "0")
    await db.set_setting("llm_skill_archive_days", str(body.skill_archive_days))
    await db.set_setting("llm_max_steps", str(body.max_steps))
    await db.set_setting("llm_auto_decompose", "1" if body.auto_decompose else "0")
    await db.set_setting("llm_stop_containers_on_quit", "1" if body.stop_containers_on_quit else "0")
    await db.set_setting("llm_loop_nudge", str(body.loop_nudge))
    await db.set_setting("llm_loop_stop", str(body.loop_stop))
    await db.set_setting("llm_ui_theme", body.ui_theme)
    await db.set_setting("llm_ui_motion", body.ui_motion)
    apply_loop_config()  # clamp + write config.* so the engine picks up changes without a restart
    _ctx_cache.clear()  # re-detect context window after a provider change (_save_role_models did
    #                     it for the models; the servers may have moved since)
    # Switching provider keeps the model NAMES, and they rarely carry over: LM Studio uses
    # "qwen3.6-27b@q4_k_s", Ollama uses "qwen3.8:27b-mlx". The run then dies on a raw provider 400
    # ("invalid model name") that says nothing about which of the six model roles was wrong — or, on
    # a server that answers nothing at all for an unknown name, it simply HANGS. Observed: a session
    # sat for three hours against a provider that did not have the configured model.
    #
    # This lived inside a since-removed route for twelve days, where `body` does not exist. It never ran:
    # the bare `except Exception` below swallowed the NameError and reported "no models available",
    # so the one warning designed to catch a provider/model mismatch was silent the whole time.
    # Non-blocking — the model may simply not be pulled yet.
    # A role qualified with a server id that is no longer configured runs on the primary — said on
    # the save that removed the server (the same helper the narrow server routes use).
    warnings: list[str] = removed_server_warnings(
        _servers, {label: getattr(body, field) for label, field in ROLE_LABELS})

    async def _listing(server):
        try:
            return await asyncio.wait_for(_list_models(server.base_url, server.api_key), timeout=5.0)
        except Exception:                           # unreachable provider is not a save failure
            return None
    listings = dict(zip([s.id for s in _servers], await asyncio.gather(*(_listing(s) for s in _servers))))
    available = listings.get(_primary.id)
    if available:
        roles = {"Main model": body.model}
        # "Use one model for everything" runs every role on the main model, and Settings greys the
        # role fields out — so a name left in one of them is not used, and warning about it names a
        # model the person never chose, beside the one they just picked from the provider's own list.
        # A role placed on ANOTHER server is the exception: single-model mode honours it.
        for label, name in (("Utility model", body.utility_model),
                            ("Execution model", body.execution_model),
                            ("Decomposition model", body.decomposition_model),
                            ("Verification model", body.verification_model)):
            if model_servers.honoured_role(name, LLM_SETTINGS):
                roles[label] = name
        anywhere = set().union(*(set(v) for v in listings.values() if v))

        def _missing(name: str) -> bool:
            sid, mid = model_servers.split_ref(name)
            if sid is None:
                return name not in anywhere
            there = listings.get(sid)
            return there is not None and mid not in there   # an unreachable server is not a verdict
        missing = [f"{label} ({name})" for label, name in roles.items() if name and _missing(name)]
        if missing:
            warnings.append(
                "Not available on this provider: " + "; ".join(missing)
                + ". It offers: " + ", ".join(sorted(available)[:12]) + ".")
    return {"ok": True, "warnings": warnings, "model_servers_version": _written_version}


# ---- GitHub bot integration -----------------------------------------------
def _repo_manager():
    from glyph.github.manager import RepoManager
    from glyph import config
    workspace = LLM_SETTINGS.get("workspace") or config.DEFAULT_WORKSPACE
    return RepoManager(app.state.db, _github_auth(), workspace)


_GITHUB_AUTH = None


def _pat_identity() -> tuple[str, int] | None:
    login, uid = LLM_SETTINGS.get("github_bot_login") or "", str(LLM_SETTINGS.get("github_bot_id") or "")
    return (login, int(uid)) if login and uid.isdigit() else None


def _github_auth():
    """The one GithubAuth: which credential each repository uses (an app covering it, else the PAT),
    reading the settings live so a saved app or token applies at once."""
    global _GITHUB_AUTH
    if _GITHUB_AUTH is None:
        from glyph.github.app_auth import GithubAuth
        _GITHUB_AUTH = GithubAuth(lambda: LLM_SETTINGS.get("github_apps") or {},
                                  lambda: LLM_SETTINGS.get("github_bot_token", ""),
                                  pat_identity_getter=_pat_identity, save_app=_save_github_app)
    return _GITHUB_AUTH


async def _save_github_app(record: dict) -> None:
    """Store (or replace) the app for `record["owner"]` — in memory and as the `llm_github_apps` setting."""
    owner = str(record["owner"]).lower()
    apps = {**(LLM_SETTINGS.get("github_apps") or {}), owner: record}
    LLM_SETTINGS["github_apps"] = apps
    await app.state.db.set_setting("llm_github_apps", json.dumps(apps))
    _github_auth().forget(owner)
    _apply_bot_identity()


async def _drop_github_app(owner: str) -> dict | None:
    apps = dict(LLM_SETTINGS.get("github_apps") or {})
    gone = apps.pop(owner.lower(), None)
    if gone is not None:
        LLM_SETTINGS["github_apps"] = apps
        await app.state.db.set_setting("llm_github_apps", json.dumps(apps))
        _github_auth().forget(owner)
        _apply_bot_identity()
    return gone


class GithubToken(BaseModel):
    token: str


def _apply_bot_identity() -> None:
    """Hand the bot identity to the co-author line on Glyph's commits: the app's bot when exactly one
    app is connected (the shell's commit hook cannot tell repositories apart), else the PAT's account."""
    from glyph.github import coauthor
    apps = list((LLM_SETTINGS.get("github_apps") or {}).values())
    if len(apps) == 1 and apps[0].get("bot_login") and apps[0].get("bot_id"):
        coauthor.configure(apps[0]["bot_login"], apps[0]["bot_id"])
        return
    coauthor.configure(LLM_SETTINGS.get("github_bot_login") or None,
                       LLM_SETTINGS.get("github_bot_id") or None)


async def _refresh_bot_identity(*, keep_on_failure: bool) -> str | None:
    """Ask GitHub who the bot token is and cache (login, id). On failure the cache is kept when
    `keep_on_failure` (a boot that is offline) and cleared otherwise (a new token: the old identity
    is not this token's). Never raises."""
    from glyph.github.app_auth import AppError
    got, rejected = None, False
    try:
        async with asyncio.timeout(20):
            got = await _repo_manager().identity(raise_rejected=True)   # best-effort; ok if gh missing/offline
    except AppError:
        rejected = True              # GitHub said no: the cached account is not one this token works as
    except Exception:                                    # noqa: BLE001 - timeout, gh, network
        got = None
    if got is None and keep_on_failure and not rejected:
        return LLM_SETTINGS.get("github_bot_login") or None
    login, uid = got if got else ("", "")
    LLM_SETTINGS["github_bot_login"] = login
    LLM_SETTINGS["github_bot_id"] = str(uid)
    try:
        await app.state.db.set_setting("llm_github_bot_login", login)
        await app.state.db.set_setting("llm_github_bot_id", str(uid))
    except Exception:                                    # noqa: BLE001 - the cache in memory stands
        pass
    _apply_bot_identity()
    return login or None


@app.put("/api/github/token")
async def set_github_token(body: GithubToken):
    LLM_SETTINGS["github_bot_token"] = body.token.strip()
    await app.state.db.set_setting("llm_github_bot_token", body.token.strip())
    _github_auth().invalidate()
    login = await _refresh_bot_identity(keep_on_failure=False)
    return {"ok": True, "bot_login": login}


_GITHUB_SETUP = None


def _github_setup():
    global _GITHUB_SETUP
    if _GITHUB_SETUP is None:
        from glyph.github.app_setup import SetupStates
        _GITHUB_SETUP = SetupStates()
    return _GITHUB_SETUP


class AppManifestBody(BaseModel):
    owner: str
    origin: str


class AppManualBody(BaseModel):
    owner: str
    app_id: int
    pem: str


def _back(origin: str, **query) -> Response:
    """Send the browser back into Glyph (a GitHub callback ends in a page, not JSON)."""
    from urllib.parse import urlencode
    from fastapi.responses import RedirectResponse
    return RedirectResponse(f"{origin or ''}/?{urlencode(query)}", status_code=302)


@app.post("/api/github/app/manifest")
async def github_app_manifest(body: AppManifestBody):
    """The app GitHub should create for `owner`, and the GitHub page to post it to (form field
    `manifest`). The person presses Create there; GitHub then sends the browser to /created."""
    from glyph.github import app_setup
    try:
        origin = app_setup.check_origin(body.origin)
        owner, kind = await app_setup.owner_type(_github_auth(), app_setup.check_owner(body.owner))
    except app_setup.SetupError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:                             # noqa: BLE001 - network
        return JSONResponse({"ok": False, "error": f"GitHub could not be reached ({type(exc).__name__})"},
                            status_code=502)
    existing = owner.lower() in (LLM_SETTINGS.get("github_apps") or {})
    state = _github_setup().new(owner, kind, origin)
    return {"ok": True, "action": app_setup.action_url(owner, kind, state),
            "manifest": app_setup.manifest(owner, origin, existing=existing)}


@app.get("/api/github/app/created")
async def github_app_created(code: str = "", state: str = ""):
    """GitHub's return after Create: exchange the code for the app, then on to installing it."""
    from fastapi.responses import RedirectResponse
    from glyph.github import app_setup
    from glyph.github.app_auth import install_url
    entry = _github_setup().take(state)
    if entry is None:
        return _back("", github="error", reason="expired")
    try:
        record = await app_setup.convert(_github_auth(), code, entry)
    except Exception:                                    # noqa: BLE001 - SetupError or network; no detail leaks
        return _back(entry["origin"], github="error", reason="not-created")
    await _save_github_app(record)
    return RedirectResponse(install_url(record), status_code=302)


@app.get("/api/github/app/installed")
async def github_app_installed(installation_id: int = 0, setup_action: str = ""):
    """GitHub's return after Install: record which installation is this app's, then back to Repos."""
    from glyph.github import app_setup
    auth = _github_auth()
    for record in list((LLM_SETTINGS.get("github_apps") or {}).values()):
        account = await app_setup.installation_account(auth, record, installation_id)
        if account and account.lower() == str(record["owner"]).lower():
            await _save_github_app({**record, "installation_id": int(installation_id)})
            return _back(record.get("origin") or "", github="connected", owner=record["owner"])
    return _back("", github="error", reason="unknown-installation")


@app.post("/api/github/app/manual")
async def github_app_manual(body: AppManualBody, request: Request):
    """An app made by hand on GitHub: its id and private key."""
    from glyph.github import app_setup
    auth = _github_auth()
    try:
        owner, kind = await app_setup.owner_type(auth, app_setup.check_owner(body.owner))
        record = await app_setup.app_from_key(auth, owner, kind, body.app_id, body.pem,
                                              f"{request.url.scheme}://{request.url.netloc}")
    except app_setup.SetupError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:                             # noqa: BLE001 - network
        return JSONResponse({"ok": False, "error": f"GitHub could not be reached ({type(exc).__name__})"},
                            status_code=502)
    await _save_github_app(record)
    await auth.check(owner)                        # finds and records the installation, if there is one
    return {"ok": True, "owner": owner, "slug": record["slug"], "bot_login": record["bot_login"]}


@app.delete("/api/github/app/{owner}")
async def github_app_disconnect(owner: str):
    """Forget the app here. It stays on GitHub — the link is where to delete or uninstall it."""
    from glyph.github.app_auth import manage_url
    gone = await _drop_github_app(owner)
    if gone is None:
        return JSONResponse({"ok": False, "error": f"no app connected for {owner}"}, status_code=404)
    return {"ok": True, "manage_url": manage_url(gone)}


@app.get("/api/github/status")
async def github_status():
    """Each connection as GitHub answered just now (cached a minute) — never "connected" over a
    credential GitHub refuses — and, per repository, which connection Glyph reaches it through."""
    from glyph.github.manager import gh_available
    auth = _github_auth()
    connections = await auth.status()
    repos = {}
    for r in await app.state.db.list_github_repos():
        try:
            repos[r["slug"]] = await auth.via(r.get("url") or r["slug"])
        except ValueError:
            repos[r["slug"]] = "none"
    return {"configured": any(c["state"] == "ok" for c in connections),
            "bot_login": LLM_SETTINGS.get("github_bot_login") or None,
            "gh_available": gh_available(), "connections": connections, "repos": repos}


@app.get("/api/github/repos")
async def list_github_repos():
    return await app.state.db.list_github_repos()


class RepoAdd(BaseModel):
    url: str
    default_branch: str | None = None
    autonomy_level: str = "propose"


@app.post("/api/github/repos")
async def add_github_repo(body: RepoAdd):
    from glyph.github.dispatch import ensure_repo_project
    try:
        row = await _repo_manager().add_and_clone(
            body.url, body.default_branch, autonomy_level=body.autonomy_level)
        # Eagerly create the repo's project (pointed at the clone) so it shows up in the project list
        # right away and you can open Improve — no need to dispatch a github run first.
        row["project_id"] = await ensure_repo_project(app.state.db, row)
        return {"ok": True, "repo": row}
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


@app.delete("/api/github/repos/{slug}")
async def remove_github_repo(slug: str, purge: bool = False):
    """Remove a repo. By default this only UNLINKS it (everything Glyph learned is kept, so re-adding
    picks up where you left off). With `purge`, also forget what it learned — the proposal board, the
    outcome memory, the autopilot/steward state and the issue
    watermarks — so re-adding the same repo genuinely starts from scratch. The local clone and past
    sessions are kept either way."""
    repo = next((r for r in await app.state.db.list_github_repos() if r.get("slug") == slug), None)
    project_id = (repo or {}).get("project_id") or f"github__{slug}"
    await app.state.db.remove_github_repo(slug)
    if not purge:
        return {"ok": True, "purged": False}
    # Stop a shift first: a live autopilot loop holds this project's ledger path and would re-create
    # the very directory and rows we're about to delete.
    task = _autopilot_tasks.pop(project_id, None)
    if task is not None:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
    await app.state.db.purge_repo_state(slug, project_id)
    # `purge_repo_state` ends in `delete_project`, the same row removal `DELETE /api/projects/{id}`
    # performs — so this path leaks the provisioned Fennara subprocess in exactly the same way, and
    # GitHub-sourced projects are the population it hurts most.
    await _godot_prov._release_provisioned(project_id)
    _autopilot_logs.pop(project_id, None)
    from glyph.persistence import initiative_shots
    initiative_shots.delete_shots(f"__reference__{project_id}")   # the quality bar lives outside the
    initiative_shots.delete_shots(f"__reference__{project_id}__staging")   # project dir removed below
    import shutil
    shutil.rmtree(project_dir(project_id), ignore_errors=True)   # board, outcomes, orientation
    return {"ok": True, "purged": True}


class RepoAutonomy(BaseModel):
    level: str


@app.put("/api/github/repos/{slug}/autonomy")
async def set_repo_autonomy(slug: str, body: RepoAutonomy):
    if body.level not in ("manual", "propose", "auto"):
        return JSONResponse({"ok": False, "error": "bad autonomy level"}, status_code=400)
    await app.state.db.set_github_repo_autonomy(slug, body.level)
    return {"ok": True}


class RepoDesk(BaseModel):
    mode: str
    scope: str = "all"
    branch: str = ""
    project_id: str = ""


@app.put("/api/github/repos/{slug}/desk")
async def set_repo_desk(slug: str, body: RepoDesk):
    """The issue desk's setting for one repository: Off, Investigate, Fix issues, or Autopilot (Fix issues
    and Glyph finds bugs on beta itself), all open issues or only new ones, and the branch Glyph works on.
    Every on-mode needs a branch — it is what the copy is made of, and what a fix merges into."""
    if body.mode not in ("off", "investigate", "fix", "autopilot") or body.scope not in ("all", "new"):
        return JSONResponse({"ok": False, "error": "bad desk setting"}, status_code=400)
    if body.mode != "off" and not body.branch.strip():
        return {"ok": False, "error": "pick the branch Glyph works on first"}
    if body.mode != "off" and not body.project_id.strip():
        # The runs land in this project; without one they would land nowhere the person looks.
        return {"ok": False, "error": "say which project this repository is investigated for"}
    hunt = body.mode == "autopilot"
    await app.state.db.set_desk(slug, mode="fix" if hunt else body.mode, scope=body.scope,
                                branch=body.branch.strip(), project_id=body.project_id, hunt=hunt)
    if body.mode != "off":
        desk = getattr(app.state, "issue_desk", None)
        if desk is not None:
            desk.wake()
    return {"ok": True, "desk": {"mode": body.mode, "scope": body.scope,
                                 "branch": body.branch.strip(), "project_id": body.project_id}}


# ---- the issue desk: the project's confirmed beta deploys (steps 3–5 design §5) ------------------
class DeployConfirm(BaseModel):
    folder: str
    command: str
    beta_url: str
    parts: list[str] = []


@app.get("/api/projects/{project_id}/deploy/candidates")
async def deploy_candidates(project_id: str):
    """The deploy scripts code can see in the project's folders — read, never run."""
    from dataclasses import asdict
    from glyph.github.desk_deploy import find_candidates
    parts = await app.state.db.list_parts(project_id)
    return {"ok": True, "candidates": [asdict(c) for c in find_candidates(parts)]}


@app.get("/api/projects/{project_id}/desk")
async def project_desk(project_id: str):
    """What the issue desk saw, does and waits on for this project's repositories: its last pass over
    each (when, whether GitHub answered, what it skipped and why) and every issue it holds — never
    `seen` (left alone as older than "New from now on") or `closed`. Also how the app came up for the
    last run (`app`) and why a stopped issue stopped — the environment's trouble is shown here, never
    in the issue. The pass and `app` are memory only: after a restart a repository reads "not checked
    yet" until the next pass."""
    from glyph.github.desk_fix import braked
    db = app.state.db
    desk = getattr(app.state, "issue_desk", None)
    passes = getattr(desk, "passes", {}) if desk is not None else {}
    repos = []
    for repo in await db.list_desk_repos():
        if (repo.get("desk_project_id") or "") != project_id:
            continue
        slug, base = repo["slug"], (repo.get("url") or "").rstrip("/")
        seen = passes.get(slug) or {}
        titles = seen.get("titles") or {}
        issues = [{"number": r["number"], "title": titles.get(r["number"], ""), "state": r["state"],
                   "since": r.get("updated_at"), "session_id": r.get("session_id") or "",
                   "pr_number": r.get("pr_number") or 0, "reason": r.get("reason") or "",
                   # Why the desk is not moving it on (stopped, a deploy that waits, shipped untested):
                   # Glyph's business, so it is shown here and never written in the issue (30/11).
                   "stopped_why": (r.get("stopped_why") or "")
                   if r["state"] in ("stopped", "deploy-wait", "revert-wait", "shipped", "proposed") else "",
                   "url": f"{base}/issues/{r['number']}"}
                  for r in await db.list_desk_issues(slug) if r["state"] not in ("seen", "closed")]
        skipped = [{"number": n, "title": titles.get(n, ""), "reason": why, "url": f"{base}/issues/{n}"}
                   for n, why in sorted((seen.get("skipped") or {}).items())]
        repos.append({"slug": slug, "mode": repo.get("desk_mode"), "hunt": bool(repo.get("desk_hunt")),
                      "scope": repo.get("desk_scope"),
                      "branch": repo.get("desk_branch") or "", "checked_at": seen.get("checked_at"),
                      "ok": seen.get("ok"), "error": seen.get("error") or "", "seen": seen.get("seen") or 0,
                      "issues": issues, "skipped": skipped,
                      "braked": braked(repo),
                      "setup": await desk.setup.describe(slug) if desk is not None else None,
                      "app": (getattr(desk, "apps", {}) if desk is not None else {}).get(slug)})
    poll = getattr(desk, "poll_seconds", None) or LLM_SETTINGS.get("github_poll_seconds", 300)
    proj = await db.get_project(project_id) or {}
    return {"ok": True, "poll_seconds": float(poll),
            "start_containers": bool(proj.get("desk_start_containers")),
            "error": getattr(desk, "last_error", None) if desk is not None else None, "repos": repos}


@app.get("/api/projects/{project_id}/desk/history")
async def project_desk_history(project_id: str, limit: int = 100):
    """Everything the issue desk found, fixed, tested and merged for this project, newest first, each with
    the runs behind it — finished work too, which `/desk` leaves out."""
    from glyph.github.desk_history import history
    return await history(app.state.db, project_id, limit=limit)


@app.get("/api/projects/{project_id}/deploys")
async def list_deploys(project_id: str):
    """`changed`: the script is no longer what the person confirmed. Said NOW, not only when a deploy
    is due — before (30/11) the "confirm again" only appeared once a merged fix already waited on it."""
    from glyph.github.desk_deploy import fingerprint
    deploys = await app.state.db.list_desk_deploys(project_id)
    return {"ok": True, "deploys": [{**d, "changed": fingerprint(d["folder"], d["command"]) != d.get("fingerprint")}
                                    for d in deploys]}


@app.put("/api/projects/{project_id}/deploys")
async def confirm_deploy(project_id: str, body: DeployConfirm):
    """The person confirms one found deploy: folder + one of the commands code found there (never free
    text), the beta address (https), and the parts it covers. Remembered with a fingerprint."""
    import time as _time
    import uuid as _uuid
    from glyph.github.desk_deploy import find_candidates, fingerprint
    parts = await app.state.db.list_parts(project_id)
    found = {(c.folder, c.command) for c in find_candidates(parts)}
    folder = os.path.abspath(body.folder or "")
    if (folder, body.command) not in found:
        return JSONResponse({"ok": False, "error": "that is not a deploy script Glyph found in this project"},
                            status_code=400)
    if not (body.beta_url or "").startswith("https://"):
        return JSONResponse({"ok": False, "error": "the beta address must start with https://"}, status_code=400)
    names = {p["name"] for p in parts}
    if not set(body.parts) <= names:
        return JSONResponse({"ok": False, "error": "unknown part(s): " + ", ".join(sorted(set(body.parts) - names))},
                            status_code=400)
    existing = next((d for d in await app.state.db.list_desk_deploys(project_id)
                     if d["folder"] == folder and d["command"] == body.command), None)
    row = {"id": existing["id"] if existing else _uuid.uuid4().hex, "project_id": project_id, "folder": folder,
           "command": body.command, "beta_url": body.beta_url.rstrip("/"),
           "fingerprint": fingerprint(folder, body.command), "parts": list(body.parts),
           "confirmed_at": _time.time()}
    await app.state.db.put_desk_deploy(**row)
    return {"ok": True, "deploy": {**row, "state": "ok"}}


class BetaAccountsStart(BaseModel):
    deploy_id: str


@app.get("/api/projects/{project_id}/beta-accounts")
async def beta_accounts(project_id: str):
    """Whether Glyph's own beta accounts exist — by name only, never a value."""
    from glyph.github.desk_accounts import account_status
    proj = await app.state.db.get_project(project_id) or {}
    return {"ok": True, **account_status(proj.get("surfaces") or "")}


@app.post("/api/projects/{project_id}/beta-accounts")
async def make_beta_accounts(project_id: str, body: BetaAccountsStart):
    """Start the attended session that creates Glyph's beta accounts (the person watches it)."""
    from glyph.github.desk_accounts import start_accounts_session
    dep = next((d for d in await app.state.db.list_desk_deploys(project_id) if d["id"] == body.deploy_id), None)
    if dep is None:
        return JSONResponse({"ok": False, "error": "confirm the beta deploy first"}, status_code=400)
    sid = await start_accounts_session(app.state.db, app.state.engine, project_id, dep)
    return {"ok": True, "session_id": sid}


@app.delete("/api/projects/{project_id}/deploys/{deploy_id}")
async def remove_deploy(project_id: str, deploy_id: str):
    await app.state.db.delete_desk_deploy(deploy_id)
    return {"ok": True}


@app.get("/api/github/repos/{slug}/hunts")
async def list_repo_hunts(slug: str):
    """Glyph's own bug hunts on this repository's part: when, what came of it, and live status."""
    rows = await app.state.db.list_desk_hunts(slug)
    desk = getattr(app.state, "issue_desk", None)
    repo = await app.state.db.get_github_repo(slug)
    status = None
    if desk is not None and repo is not None:
        part = await desk._part_name(repo)
        status = await desk.hunt.describe(slug, repo, part)
    return {
        "ok": True,
        "hunts": [{"part": r["part"], "last_at": r["last_at"], "result": r["result"]} for r in rows],
        "status": status,
    }


@app.post("/api/github/repos/{slug}/hunts/now")
async def trigger_repo_hunt(slug: str):
    """Ask the issue desk to run a bug hunt on this repository on the next idle turn (bypasses cooldown)."""
    repo = await app.state.db.get_github_repo(slug)
    if repo is None:
        return JSONResponse({"ok": False, "error": "no such repository"}, status_code=404)
    if repo.get("desk_mode") != "fix" or not repo.get("desk_hunt"):
        return JSONResponse({"ok": False, "error": "enable Autopilot on this repository first"}, status_code=400)
    from glyph.github.desk_fix import braked
    if braked(repo):
        return {"ok": False, "error": f"{braked(repo)} fixes in a row did not pass — let Glyph go on first"}
    if not (repo.get("desk_branch") or "").strip():
        return JSONResponse({"ok": False, "error": "pick the branch Glyph works on first"}, status_code=400)
    desk = getattr(app.state, "issue_desk", None)
    if desk is None:
        return JSONResponse({"ok": False, "error": "issue desk is not running"}, status_code=503)
    if waits := await desk.setup.missing(slug):
        return {"ok": False, "error": f"the setup is missing: {waits.splitlines()[0][:200]}"}
    cached = desk.hunt.status_by_slug.get(slug)
    if cached and cached.get("state") == "capped":
        return {"ok": False, "error": cached.get("reason") or "open finds limit reached"}
    desk.hunt.request_now(slug)
    desk.wake()
    part = await desk._part_name(repo)
    status = await desk.hunt.describe(slug, repo, part)
    return {"ok": True, "queued": True, "busy": desk.model_busy(), "status": status}


@app.post("/api/github/repos/{slug}/setup/retry")
async def retry_repo_setup(slug: str):
    """The person asks the issue desk to work out again how this repository is set up."""
    desk = getattr(app.state, "issue_desk", None)
    if await app.state.db.get_github_repo(slug) is None:
        return JSONResponse({"ok": False, "error": "no such repository"}, status_code=404)
    if desk is None:
        return JSONResponse({"ok": False, "error": "issue desk is not running"}, status_code=503)
    await desk.setup.retry(slug)
    desk.wake()
    return {"ok": True}


#: A branch Glyph may pre-select as the one it works on — only when exactly one of these exists.
_DESK_BRANCH_NAMES = ("beta", "dev", "staging")


@app.get("/api/github/repos/{slug}/branches")
async def list_repo_branches(slug: str):
    try:
        res = await _repo_manager().list_branches(slug)
    except KeyError:
        return JSONResponse({"ok": False, "error": f"unknown repo: {slug}"}, status_code=404)
    if not res.get("ok"):
        return res
    names = res.get("branches") or []
    candidates = [b for b in names if b in _DESK_BRANCH_NAMES]
    return {"ok": True, "branches": names, "suggested": candidates[0] if len(candidates) == 1 else ""}


class BranchCreate(BaseModel):
    name: str


def _branch_name_problem(name: str) -> str:
    """Why `name` cannot be a new branch, or "". The name goes into a GitHub API path, so only plain
    names pass; `glyph/…` is where Glyph's own fix branches live, and a branch called `glyph` would
    make every one of them impossible to create."""
    parts = name.split("/")
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", name) or ".." in name or name.endswith(".")
            or any(not p or p.startswith(".") or p.endswith(".lock") for p in parts)):
        return "a branch name is letters, digits, and - _ . / between them"
    return "names starting with glyph are kept for Glyph's own branches" if parts[0] == "glyph" else ""


@app.post("/api/github/repos/{slug}/branches")
async def create_repo_branch(slug: str, body: BranchCreate):
    """Create the branch the issue desk will work on, on GitHub, from the default branch as GitHub says
    it now. Only on the person's click: a new branch is a decision about how the repository ships. The
    local folder is not touched and the desk setting is not changed; a name that exists is left as it is."""
    name = body.name.strip()
    problem = _branch_name_problem(name)
    if problem:
        return JSONResponse({"ok": False, "error": problem}, status_code=400)
    try:
        default = await _repo_manager().repo_default_branch(slug)
        if not default.get("ok"):
            return default
        made = await _repo_manager().ensure_branch(slug, name, default["default_branch"])
    except KeyError:
        return JSONResponse({"ok": False, "error": f"unknown repo: {slug}"}, status_code=404)
    if not made.get("ok"):
        return made
    return {"ok": True, "branch": name, "from": default["default_branch"], "created": bool(made.get("created"))}


@app.post("/api/github/repos/{slug}/sync")
async def sync_github_repo(slug: str):
    try:
        return await _repo_manager().sync(slug)
    except KeyError:
        return JSONResponse({"ok": False, "error": f"unknown repo: {slug}"}, status_code=404)


@app.get("/api/github/repos/{slug}/issues")
async def list_repo_issues(slug: str, state: str = "open"):
    try:
        res = await _repo_manager().list_issues(slug, state)
    except KeyError:
        return JSONResponse({"ok": False, "error": f"unknown repo: {slug}"}, status_code=404)
    # Attach each issue's Glyph run-state (latest fix/triage session + PR outcome) so the frontend
    # board can show what's in progress / done / left without opening each session.
    if res.get("ok") and res.get("issues"):
        runs = await app.state.db.github_runs_for_project(await _github_project(slug))
        for issue in res["issues"]:
            issue["glyph"] = runs.get(issue.get("number"))
    return res


async def _github_project(slug: str) -> str:
    repo = await app.state.db.get_github_repo(slug)
    return (repo or {}).get("project_id") or config.DEFAULT_PROJECT


@app.post("/api/github/repos/{slug}/issues/{number}/{action}")
async def dispatch_repo_issue(slug: str, number: int, action: str):
    """Kick off a repo-scoped agent run to triage/comment/fix an issue (the issue-browser buttons)."""
    if action not in ("triage", "comment", "fix"):
        return JSONResponse({"ok": False, "error": "bad action"}, status_code=400)
    from glyph.github.dispatch import dispatch_issue_run
    session_id = await dispatch_issue_run(app.state.db, app.state.engine, slug, number, action)
    if not session_id:
        return JSONResponse({"ok": False, "error": f"unknown repo: {slug}"}, status_code=404)
    return {"ok": True, "session_id": session_id, "project_id": await _github_project(slug)}


@app.get("/api/github/repos/{slug}/pulls")
async def list_repo_pulls(slug: str, state: str = "open"):
    try:
        return await _repo_manager().list_prs(slug, state)
    except KeyError:
        return JSONResponse({"ok": False, "error": f"unknown repo: {slug}"}, status_code=404)


@app.post("/api/github/repos/{slug}/pulls/{number}/{action}")
async def dispatch_repo_pr(slug: str, number: int, action: str):
    """Kick off a run to review/comment a pull request (the PR-browser buttons)."""
    if action not in ("review", "comment"):
        return JSONResponse({"ok": False, "error": "bad action"}, status_code=400)
    from glyph.github.dispatch import dispatch_pr_run
    session_id = await dispatch_pr_run(app.state.db, app.state.engine, slug, number, action)
    if not session_id:
        return JSONResponse({"ok": False, "error": f"unknown repo: {slug}"}, status_code=404)
    return {"ok": True, "session_id": session_id, "project_id": await _github_project(slug)}


@app.post("/api/github/repos/{slug}/review")
async def dispatch_repo_review(slug: str):
    """Kick off a proactive codebase review that opens issues for what it finds."""
    from glyph.github.dispatch import dispatch_review_run
    session_id = await dispatch_review_run(app.state.db, app.state.engine, slug)
    if not session_id:
        return JSONResponse({"ok": False, "error": f"unknown repo: {slug}"}, status_code=404)
    return {"ok": True, "session_id": session_id, "project_id": await _github_project(slug)}


class CredsBody(BaseModel):
    username: str
    password: str


@app.put("/api/auth/credentials")
async def set_credentials(request: Request, body: CredsBody):
    from glyph.auth import hash_password, peer_is_loopback
    from glyph.phone.proxied import is_proxied
    # Fix 2: when network access is on, only loopback clients may rotate credentials — and a
    # request the serve listener carried is never one, network access on or off.
    if ((LLM_SETTINGS["network_access"] or is_proxied(request.scope)) and not peer_is_loopback(request)):
        return JSONResponse({"ok": False, "error": "credentials can only be set locally"}, status_code=403)
    # Fix 3: reject empty username or password
    if not body.username.strip() or not body.password:
        return JSONResponse({"ok": False, "error": "username and password are required"}, status_code=400)
    LLM_SETTINGS["auth_username"] = body.username
    LLM_SETTINGS["auth_password_hash"] = hash_password(body.password)
    await app.state.db.set_setting("llm_auth_username", body.username)
    await app.state.db.set_setting("llm_auth_password_hash", LLM_SETTINGS["auth_password_hash"])
    return {"ok": True}


async def _phone_view(state) -> dict:
    return {"enabled": await app.state.db.get_setting("phone.enabled") == "1",
            "listener": app.state.phone_listener.running,
            "has_credentials": bool(LLM_SETTINGS["auth_username"] and LLM_SETTINGS["auth_password_hash"]),
            "state": _dc_asdict(state)}


def _phone_local_only(request: Request):
    # Turning the door off from the phone would be fine, turning it on only makes sense locally;
    # both stay local for v1. A proxied request's peer is 127.0.0.1, so only peer_is_loopback tells.
    from glyph.auth import peer_is_loopback
    if not peer_is_loopback(request):
        return JSONResponse({"ok": False, "error": "can only be changed locally"}, status_code=403)
    return None


@app.get("/api/phone")
async def phone_status():
    from glyph.phone.tailscale import serve_status
    return await _phone_view(await serve_status(config.SERVE_PORT))


@app.post("/api/phone/enable")
async def phone_enable(request: Request):
    if (refused := _phone_local_only(request)) is not None:
        return refused
    # Two quick clicks would otherwise interleave: one start() stops the other's half-built
    # listener, and a rollback stops the listener the other call reported as running.
    async with app.state.phone_lock:
        return await _phone_enable()


async def _phone_enable():
    from glyph.phone.tailscale import ServeState, serve_on
    listener = app.state.phone_listener
    if not (LLM_SETTINGS["auth_username"] and LLM_SETTINGS["auth_password_hash"]):
        # The phone has to log in, and a login needs credentials.
        view = await _phone_view(ServeState(problem="no_credentials", detail=(
            "Set a username and password first; the phone logs in with them.")))
        return JSONResponse(view | {"problem": "no_credentials"}, status_code=409)
    was_running = listener.running
    try:
        await listener.start(app, config.SERVE_PORT)
    except OSError as exc:
        view = await _phone_view(ServeState(problem="port_busy", detail=(
            f"Port {config.SERVE_PORT} is not free: {exc}")))
        return JSONResponse(view | {"problem": "port_busy"}, status_code=409)
    state = await serve_on(config.SERVE_PORT)
    if not state.ok:
        if not was_running:                       # leave everything as we found it
            await listener.stop()
        return JSONResponse(await _phone_view(state), status_code=409)
    await app.state.db.set_setting("phone.enabled", "1")
    return await _phone_view(state)


@app.post("/api/phone/disable")
async def phone_disable(request: Request):
    from glyph.phone.tailscale import serve_off
    if (refused := _phone_local_only(request)) is not None:
        return refused
    async with app.state.phone_lock:
        state = await serve_off(config.SERVE_PORT)
        await app.state.phone_listener.stop()
        await app.state.db.set_setting("phone.enabled", "0")
        return await _phone_view(state)


@app.get("/api/phone/qr.svg")
async def phone_qr():
    import segno
    from glyph.phone.tailscale import serve_status
    state = await serve_status(config.SERVE_PORT)
    if not state.url:
        return JSONResponse({"ok": False, "error": "the phone door has no address yet"}, status_code=404)
    return Response(segno.make(state.url, error="m").svg_inline(scale=6), media_type="image/svg+xml")


def _device_name(ua: str) -> str:
    for needle, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Macintosh", "Mac"),
                         ("Windows", "Windows"), ("Linux", "Linux")):
        if needle in ua:
            return name
    return "Browser"


class PushKeys(BaseModel):
    p256dh: str
    auth: str


class PushSubscribeBody(BaseModel):
    endpoint: str
    keys: PushKeys
    device: str = ""
    origin_url: str = ""


class PushPatchBody(BaseModel):
    device: str | None = None
    prefs: dict[str, bool] | None = None


@app.get("/api/push/public-key")
async def push_public_key():
    from glyph.phone.push import vapid_keys
    return {"key": (await vapid_keys(app.state.db))[1]}


@app.post("/api/push/subscribe")
async def push_subscribe(body: PushSubscribeBody, request: Request):
    from glyph.phone import push as push_mod
    # The server POSTs to this endpoint, so it must be a real push service over https, not any URL.
    if not (body.endpoint.startswith("https://") or push_mod._ALLOW_INSECURE_ENDPOINTS):
        return JSONResponse({"ok": False, "error": "endpoint must be https"}, status_code=400)
    if body.origin_url and not body.origin_url.startswith("https://"):
        return JSONResponse({"ok": False, "error": "origin_url must be https"}, status_code=400)
    # The user agent names the device; the page's own label is only for a browser it cannot place.
    ua_name = _device_name(request.headers.get("user-agent", ""))
    device = ua_name if ua_name != "Browser" else (body.device.strip() or ua_name)
    row = await app.state.db.add_push_subscription(
        uuid.uuid4().hex, body.endpoint, body.keys.p256dh, body.keys.auth, device, body.origin_url)
    return {"id": row["id"]}


@app.get("/api/push/subscriptions")
async def push_subscriptions():
    return [{k: v for k, v in r.items() if k not in ("p256dh", "auth")}
            for r in await app.state.db.list_push_subscriptions()]


@app.patch("/api/push/subscriptions/{sub_id}")
async def push_patch(sub_id: str, body: PushPatchBody):
    if not await app.state.db.update_push_subscription(sub_id, body.device, body.prefs):
        return JSONResponse({"ok": False, "error": "no such device"}, status_code=404)
    return {"ok": True}


@app.delete("/api/push/subscriptions/{sub_id}")
async def push_delete(sub_id: str):
    await app.state.db.delete_push_subscription(sub_id)
    return {"ok": True}


@app.post("/api/push/subscriptions/{sub_id}/test")
async def push_test(sub_id: str):
    from glyph.phone.push import send, vapid_keys
    sub = await app.state.db.get_push_subscription(sub_id)
    if not sub:
        return JSONResponse({"ok": False, "error": "no such device"}, status_code=404)
    result = await send(sub, {"title": "Glyph", "body": "Test notification", "tag": "glyph-test",
                              "url": sub["origin_url"] + "/"}, (await vapid_keys(app.state.db))[0])
    if result == "gone":
        await app.state.db.delete_push_subscription(sub_id)
    elif result == "ok":
        await app.state.db.touch_push_subscription(sub_id)
    return {"ok": result == "ok", "result": result}


class NetworkBody(BaseModel):
    enabled: bool


@app.put("/api/auth/network")
async def set_network(body: NetworkBody, request: Request):
    from glyph.auth import peer_is_loopback
    # This route is exempt from the general auth middleware so local users can change the setting.
    # Both enabling and disabling require a local peer or a valid session; otherwise a LAN caller
    # could disable authentication and then use the still-bound listener without a login.
    if not peer_is_loopback(request) and not _valid_session(request.cookies.get("glyph_session")):
        return JSONResponse({"ok": False, "error": "can only be changed locally or with an authenticated session"},
                            status_code=403)
    if body.enabled and not (LLM_SETTINGS["auth_username"] and LLM_SETTINGS["auth_password_hash"]):
        return JSONResponse({"ok": False, "error": "set username and password first"}, status_code=400)
    LLM_SETTINGS["network_access"] = bool(body.enabled)
    await app.state.db.set_setting("llm_network_access", "1" if body.enabled else "0")
    return {"ok": True, "network_access": LLM_SETTINGS["network_access"]}


@app.get("/api/auth/status")
async def auth_status(request: Request):
    from glyph.auth import peer_is_loopback
    from glyph.phone.proxied import is_proxied
    token = request.cookies.get("glyph_session")
    authed = ((not LLM_SETTINGS["network_access"] and not is_proxied(request.scope))
              or peer_is_loopback(request) or _valid_session(token))
    return {"network_access": LLM_SETTINGS["network_access"],
            "has_credentials": bool(LLM_SETTINGS["auth_username"] and LLM_SETTINGS["auth_password_hash"]),
            "authed": authed}


class ApprovalResolve(BaseModel):
    approved: bool


@app.post("/api/approvals/{approval_id}")
async def resolve_approval(approval_id: str, body: ApprovalResolve):
    approvals.resolve(approval_id, body.approved)
    return {"ok": True}


class ClarifyResolve(BaseModel):
    answer: str


@app.post("/api/clarify/{clarify_id}")
async def resolve_clarify(clarify_id: str, body: ClarifyResolve):
    approvals.resolve(clarify_id, body.answer)
    return {"ok": True}


class PasswordResolve(BaseModel):
    password: str


@app.post("/api/passwords/{password_id}")
async def resolve_password(password_id: str, body: PasswordResolve):
    # The password resolves the waiting sudo prompt and is held only in backend memory by the
    # shell tool, for as long as the session lives. It is never broadcast, logged, or persisted.
    approvals.resolve(password_id, body.password)
    return {"ok": True}


class EscalationResolve(BaseModel):
    decision: str  # "override" | "retry" | "stop"


@app.post("/api/escalations/{escalation_id}")
async def resolve_escalation(escalation_id: str, body: EscalationResolve):
    decision = body.decision if body.decision in ("override", "retry", "stop") else "stop"
    approvals.resolve(escalation_id, decision)
    return {"ok": True}


class RunPlanRequest(BaseModel):
    text: str = "Execute the plan."
    override: bool = False   # the human's explicit "run it anyway" past a failed plan review


async def _plan_review_for(session_id: str) -> tuple[dict | None, list, "object"]:
    """(session, nodes, PlanReview) for a session's tree — thin delegation to the engine's own
    lookup (Task 7), so the gate and this GET endpoint keep sharing one implementation."""
    return await engine._plan_review_for(session_id)


@app.get("/api/sessions/{session_id}/plan-review")
async def get_plan_review(session_id: str):
    """The deterministic plan review, for the UI to render on a ready tree."""
    session, nodes, review = await _plan_review_for(session_id)
    if not session:
        return {"ok": False, "error": "no such session"}
    return {"ok": True, "review": review.to_dict(), "nodes": len(nodes)}


@app.post("/api/sessions/{session_id}/run-plan")
async def run_plan(session_id: str, body: RunPlanRequest):
    # The gate itself — including the acceptance check, the queueing, and the fix-round reset for
    # a resumed run — lives on the Engine (Task 7) so the chat tool (Task 9) can share it exactly.
    return await engine.request_plan_run(session_id, body.text, override=body.override)


# ---- Living Plan endpoints -----------------------------------------------------------------------

class LivingPlanPatchBody(BaseModel):
    goal: str | None = None
    out_of_scope: list[str] | None = None
    milestones: list[dict] | None = None
    approved: bool | None = None
    pause_between_milestones: bool | None = None


class LivingPlanStartBody(BaseModel):
    text: str = ""
    pause_between_milestones: bool | None = None


async def _living_plan_store(session_id: str):
    from glyph.knowledge.living_plan import LivingPlanStore, resolve_plan_base
    session = await app.state.db.get_session(session_id)
    if not session:
        return None, None, ""
    wd = session.get("working_dir") or ""
    base = resolve_plan_base(wd, project_dir(session["project_id"]))
    return LivingPlanStore(base), session, wd


@app.get("/api/sessions/{session_id}/plan")
async def get_living_plan(session_id: str):
    """Return this session's Living Plan (or null when none exists yet)."""
    from glyph.knowledge.living_plan import render_markdown
    lp_store, session, _wd = await _living_plan_store(session_id)
    if not session or lp_store is None:
        return JSONResponse({"ok": False, "error": "no such session"}, status_code=404)
    plan = lp_store.load(session_id)
    return {
        "ok": True,
        "plan": plan.to_dict() if plan is not None else None,
        "markdown": render_markdown(plan) if plan is not None else "",
    }


@app.put("/api/sessions/{session_id}/plan")
async def put_living_plan(session_id: str, body: LivingPlanPatchBody):
    """Create or update a session's Living Plan from the UI (toggles, task checkboxes, edits)."""
    from glyph.knowledge.living_plan import LivingPlan, render_markdown, sanitize_plan
    lp_store, session, wd = await _living_plan_store(session_id)
    if not session or lp_store is None:
        return JSONResponse({"ok": False, "error": "no such session"}, status_code=404)
    cur = lp_store.load(session_id) or LivingPlan()
    raw_ms = body.milestones if body.milestones is not None else [m.to_dict() for m in cur.milestones]
    plan = sanitize_plan(
        goal=body.goal if body.goal is not None else cur.goal,
        milestones=raw_ms,
        out_of_scope=body.out_of_scope if body.out_of_scope is not None else cur.out_of_scope,
        approved=body.approved if body.approved is not None else cur.approved,
        pause_between_milestones=(
            body.pause_between_milestones
            if body.pause_between_milestones is not None
            else cur.pause_between_milestones
        ),
    )
    lp_store.save(session_id, plan, work_dir=wd)
    engine.broadcast({"type": "plan_updated", "session_id": session_id, "plan": plan.to_dict()})
    return {"ok": True, "plan": plan.to_dict(), "markdown": render_markdown(plan)}


@app.delete("/api/sessions/{session_id}/plan")
async def delete_living_plan(session_id: str):
    """Remove a session's Living Plan."""
    lp_store, session, wd = await _living_plan_store(session_id)
    if not session or lp_store is None:
        return JSONResponse({"ok": False, "error": "no such session"}, status_code=404)
    lp_store.delete(session_id, work_dir=wd)
    engine.broadcast({"type": "plan_updated", "session_id": session_id, "plan": None})
    return {"ok": True}


@app.post("/api/sessions/{session_id}/plan/start")
async def start_living_plan(session_id: str, body: LivingPlanStartBody):
    """Approve the session's Living Plan, switch out of Plan mode, and start/continue building
    using the main agent as Tech Lead (with parallel `delegate` workers)."""
    from glyph.knowledge.living_plan import plan_stats
    lp_store, session, wd = await _living_plan_store(session_id)
    if not session or lp_store is None:
        return JSONResponse({"ok": False, "error": "no such session"}, status_code=404)
    plan = lp_store.load(session_id)
    if plan is None or not plan.milestones:
        return JSONResponse({"ok": False, "error": "No plan to start yet"}, status_code=400)
    plan.approved = True
    if body.pause_between_milestones is not None:
        plan.pause_between_milestones = body.pause_between_milestones
    lp_store.save(session_id, plan, work_dir=wd)
    await app.state.db.set_plan_mode(session_id, False)
    engine.broadcast({"type": "plan_updated", "session_id": session_id, "plan": plan.to_dict()})
    engine.broadcast({"type": "session_flags", "session_id": session_id, "plan_mode": False})
    st = plan_stats(plan)
    active = st["active_milestone_id"] or plan.milestones[0].id
    # Between milestones (Continue plan after ≥1 milestone is done), drop the carried raw tool-trace
    # snapshot from earlier milestones so the next milestone starts with clean, sharp context — the
    # Living Plan (with completed task notes), chat messages, and real code on disk hold the state.
    if st["milestones_done"] > 0 and session.get("status") not in ("running", "queued"):
        forget = getattr(app.state.db, "delete_session_context", None)
        if forget is not None:
            await forget(session_id)
    prompt = (body.text or "").strip() or (
        f"The plan is approved. Start building from milestone `{active}` with high craft and "
        f"visual/UX cohesion (no placeholder stubs unless the plan explicitly asks for them). "
        f"Use parallel `delegate` workers where tracks are genuinely independent, verify both "
        f"behavior and look/feel before moving on, and keep the plan updated honestly as you go."
    )
    queued = await engine.enqueue(session_id, session["project_id"], prompt)
    if not queued:
        return JSONResponse(
            {"ok": False, "error": "A run is already queued for this session"},
            status_code=409,
        )
    return {"ok": True, "queued": True, "plan": plan.to_dict()}


class BlockedResolve(BaseModel):
    action: str
    details: str = ""


async def _task_store(session_id: str):
    """(BlueprintStore, session) for a session's task tree, or (None, None)."""
    from glyph.knowledge.blueprint import BlueprintStore, resolve_blueprint_base
    session = await app.state.db.get_session(session_id)
    if not session:
        return None, None
    base = resolve_blueprint_base(session.get("working_dir") or "",
                                  project_dir(session["project_id"]), session_id)
    return BlueprintStore(base), session


async def _apply_task_decision(session_id: str, node_id: str, action: str) -> dict:
    """Put a decision onto the TASK, not onto a waiting coroutine.

    A blocked task is no longer awaited — the run records the block and carries on — so an answer
    can arrive minutes or hours later, with nothing left to hand it to. It lands here instead: on
    the node, where the next run will read it."""
    bp, session = await _task_store(session_id)
    if bp is None:
        return {"ok": False, "error": "no such session"}
    node = bp.get_node(session_id, node_id)
    if node is None:
        return {"ok": False, "error": f"no such task: {node_id}"}
    if node.status == "in_progress" and (session.get("status") == "running"):
        return {"ok": False, "error": "that task is running right now — stop the run first", "kept": True}
    if action == "decompose":
        # Break down really breaks it down. This used to put the task back in line unchanged: the
        # next run retried the same whole task that had just blocked, and nothing said so.
        res = await engine.decompose_node(session_id, node_id)
        if not res.get("ok"):
            return {**res, "kept": True}        # the task is untouched: its question still stands
        return {"ok": True, "status": (bp.get_node(session_id, node_id) or node).status}
    answered = [node_id]
    if action == "fix":
        from glyph.agent.milestones import MARKED_DONE_BY_HAND, ancestors, mark_owed
        changed = bp.set_status(session_id, node_id, "done")          # + any rolled-up ancestors
        # Nobody judged what this did to the milestones above it, or to one judged about the plan
        # before it: marked, so the Plan tab says so and offers Run plan, instead of Done over a
        # promise nobody looked at.
        mark_owed(lambda: bp.list_nodes(session_id), lambda i: bp.get_node(session_id, i),
                  lambda n: bp.write_node(session_id, n), MARKED_DONE_BY_HAND,
                  force=[*changed, *ancestors(node_id, lambda i: bp.get_node(session_id, i))])
        answered += [c for c in changed if c != node_id]
        for c in changed:
            engine.broadcast({"type": "blueprint_updated", "session_id": session_id, "node_id": c})
    elif action == "skip":
        bp.set_status(session_id, node_id, "blocked")
    else:                                     # retry / reset / decompose all put it back in line
        bp.set_status(session_id, node_id, "todo")
    # Answered, reset or rolled up to done: every card about it is no longer a question — on this
    # screen, on every other open one, and after a refresh.
    for nid in answered:
        engine.withdraw_cards(session_id, nid)
    engine.broadcast({"type": "blueprint_updated", "session_id": session_id, "node_id": node_id})
    return {"ok": True, "status": bp.get_node(session_id, node_id).status}


@app.post("/api/blocked-tasks/{blocked_id}")
async def resolve_blocked_task(blocked_id: str, body: BlockedResolve):
    action = body.action if body.action in ("retry", "decompose", "skip", "fix") else "skip"
    # The card is not awaited any more, so `approvals.resolve` would answer nobody. The engine
    # remembers which task each card belongs to; apply the decision there.
    target = engine._blocked_cards.get(blocked_id)
    if target is None:
        return {"ok": False, "error": "that decision card is no longer known — use Reset on the task"}
    session_id, node_id = target
    bp, _session = await _task_store(session_id)
    node = bp.get_node(session_id, node_id) if bp is not None else None
    if bp is not None and (node is None or node.status in ("done", "cancelled")):
        # Done since the card was put up (a later round, or a piece answered for it) — Retry or Skip
        # here reopened done work — or gone from the plan: either way, not a question any more.
        engine.withdraw_cards(session_id, node_id)
        return {"ok": False, "error": (f"that task is already {node.status} — there is nothing left to decide"
                                       if node is not None else f"no such task: {node_id}")}
    return await _apply_task_decision(session_id, node_id, action)


class BranchConflictResolve(BaseModel):
    action: str        # keep | retry | discard


@app.post("/api/branch-conflicts/{card_id}")
async def resolve_branch_conflict(card_id: str, body: BranchConflictResolve):
    """Answer a branch-conflict card: a writing sub-agent's branch that did not land. The engine
    keeps what the card needs (the worktree is gone by now). Retry and Discard need the repository's lock and do
    not wait for it: busy is a 409, and the card stays."""
    out = await engine.resolve_branch_conflict(card_id, body.action)
    if out.get("busy"):
        return JSONResponse(out, status_code=409)
    return out


@app.post("/api/sessions/{session_id}/tasks/{node_id}/reset")
async def reset_task(session_id: str, node_id: str):
    """Put one task back in line. It becomes `todo`, so the next run's `next_leaf` walk picks it up
    when it reaches it — no need to answer a decision card that may be long gone, and no need to
    re-run anything that already succeeded."""
    return await _apply_task_decision(session_id, node_id, "retry")


@app.get("/api/sessions/{session_id}/delegations")
async def list_delegations(session_id: str):
    return await app.state.db.list_delegations(session_id)


@app.get("/api/delegations/{delegation_id}/events")
async def delegation_events(delegation_id: str):
    """One sub-agent's own thread — its steps AND what it reported. The conversation shows the
    sub-agent as a single line, so this is the only place its detail is readable."""
    return await app.state.db.get_delegation_thread(delegation_id)


@app.get("/api/delegations/{delegation_id}/behaviours")
async def delegation_behaviours(delegation_id: str):
    """Which catalogued behaviours spoke in one sub-agent's run: [{name, count, tokens}]. Beside the
    thread, not in it — the thread renders every message row as something the sub-agent said."""
    return await app.state.db.get_delegation_behaviours(delegation_id)


async def _main_listed_window() -> int:
    """The window the main model's server lists for it, or 0 — one bounded, cached listing read."""
    try:
        servers = model_servers.servers_from_settings(LLM_SETTINGS)
        server, resolved, _ = model_servers.resolve_now(
            model_servers.effective_ref(None, LLM_SETTINGS), servers)
        async with asyncio.timeout(4.0):
            listing = await model_servers.list_chat_models([server], timeout=3.0)
        return model_servers.window_in(listing, resolved)
    except Exception:   # noqa: BLE001 — unknown is the small tier
        return 0


@app.get("/api/behaviours")
async def list_behaviours(bundle: str | None = None):
    """Every catalogued behaviour (agent/behaviours.py) with what it costs when it speaks and whether
    `bundle` carries it: `{"bundle", "rows"}`. No bundle → the one the server's runs are using now
    (`bundle_for` the main model's tier, from its listed window), named in the answer so the page
    shows the server's bundle rather than one it worked out from its own copy of the settings."""
    from glyph.agent.behaviours import BUNDLES, bundle_for, listing
    from glyph.agent.run_models import large_tier
    if bundle is None:
        bundle = bundle_for(large_tier(await _main_listed_window()))
    if bundle not in BUNDLES:
        return JSONResponse({"ok": False, "error": f"no bundle {bundle!r}; the bundles are "
                                                   f"{', '.join(BUNDLES)}"}, status_code=400)
    return {"bundle": bundle, "rows": listing(bundle)}


@app.get("/api/plugins")
async def list_plugins(session_id: str | None = None):
    """Every declared plugin (glyph.plugins), priced for one session: `{"plugins": [{name, purpose,
    avoid_when, active, reason, tools, on_request_tools, price, price_when_fetched}]}`.

    `price` is what an active plugin costs per turn while it is active (its exposed schemas, plus
    the schema of any OTHER tool its own words cite, plus its words, chars/4 — the bill's own
    estimate); an inactive plugin shows 0 (law 8: off means absent). `price_when_fetched` is the
    schema cost of its `on_request` tools (github/images/browser bring nothing up front, so their
    `price` alone would misleadingly read 0). `reason` is only set when the plugin is inactive: the
    first of its own declared `needs` that the facts fail (`Plugin.why_inactive` — the SAME
    declaration `active_when` reads, so the two cannot disagree). `tools`/`on_request_tools` name
    only what the registry actually holds — a name the project disabled or that never made it into
    the registry is not listed as if it would show up.

    Built from `Engine.facts_and_registry` — the SAME (facts, registry) construction a real run of
    this session uses before its first turn, including the tools a run's KIND would also block
    (plan mode, a read-only session kind), so this listing cannot offer a tool a run would refuse.
    `track=False`: this registry is never a live run's to close."""
    eng = app.state.engine
    facts, registry = await eng.facts_and_registry(session_id or "", track=False)
    held = set(registry.names()) if registry is not None else set()
    rows = []
    for p in plugins.declared():
        is_active = p.active_when(facts)
        fetched = 0
        if is_active:
            for name in p.on_request:
                tool = registry.get(name)
                if tool is not None:
                    fetched += len(json.dumps(tool.json_schema())) // 4
        rows.append({
            "name": p.name,
            "purpose": p.purpose,
            "avoid_when": p.avoid_when,
            "active": is_active,
            "reason": p.why_inactive(facts),
            "tools": [n for n in dict.fromkeys(p.tools(registry, facts)) if n in held] if is_active else [],
            "on_request_tools": [n for n in p.on_request if n in held] if is_active else [],
            "price": plugins.price(p, registry, facts) if is_active else 0,
            "price_when_fetched": fetched,
        })
    return {"plugins": rows}


async def _list_models(base_url: str, api_key: str = "") -> list[str] | None:
    """Probe a provider and return its model IDs, or None on any failure."""
    from openai import AsyncOpenAI

    try:
        client = AsyncOpenAI(base_url=base_url, api_key=api_key or "none")
        res = await client.models.list()
        return [m.id for m in res.data]
    except Exception:
        return None


async def _models_response(base_url: str, api_key: str = "") -> dict:
    """The provider's model list for Settings. Bounded: Settings now asks on every open, and the
    client's own defaults (600 s read, two retries) let a provider that accepts the connection but
    never answers hold each request for half an hour — six of those and the browser has no
    connections left for anything else."""
    from openai import AsyncOpenAI

    try:
        client = AsyncOpenAI(base_url=base_url, api_key=api_key or "none", max_retries=0)
        res = await asyncio.wait_for(client.models.list(), timeout=15.0)
        return {"ok": True, "models": [m.id for m in res.data]}
    except asyncio.TimeoutError:
        return {"ok": False, "error": "The provider accepted the connection but did not answer within 15 s"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _real_key(base_url: str, api_key: str) -> str:
    """Settings asks with the key GET gave it, which is the mask for a stored one: stand back in the
    key of the server configured at EXACTLY that address. An address no server has gets NO key — not
    even a server named in the request, whose key would then go to whatever address came with it:
    the mask must never carry a stored key to somewhere else."""
    if api_key != _KEY_MASK:
        return api_key
    servers = model_servers.servers_from_settings(LLM_SETTINGS)
    want = (base_url or "").rstrip("/")
    return next((s.api_key for s in servers if s.base_url.rstrip("/") == want), "")


@app.get("/api/models")
async def list_models(base_url: str, api_key: str = ""):
    """Fetch the provider's model list — kept for callers that pass only a base URL."""
    return await _models_response(base_url, _real_key(base_url, api_key))


class ModelsQuery(BaseModel):
    base_url: str
    api_key: str = ""


@app.post("/api/models")
async def list_models_post(body: ModelsQuery):
    """The same list, with the key in the body: a query string is written to the server's access log,
    and Settings now fetches the list on every app start and every open."""
    return await _models_response(body.base_url, _real_key(body.base_url, body.api_key))


class NewModelServerBody(BaseModel):
    name: str
    base_url: str
    #: None or "" = no key. Sent only in this request, for this server; never returned.
    api_key: str | None = None
    parallel: int = model_servers.DEFAULT_PARALLEL


class ModelServerEditBody(BaseModel):
    """A field left out or null keeps its value. `api_key` follows glyph.key_mask: null or the mask
    keeps the stored key, "" clears it, any other value replaces it."""
    name: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    parallel: int | None = None


def _kept_rows(servers: list[model_servers.ModelServer]) -> list[dict]:
    """The configured servers as rows `normalize` keeps exactly as they are: each with its id (so
    each stored key stays with its owner) and no key (so none is changed)."""
    return [{"id": s.id, "name": s.name, "base_url": s.base_url, "api_key": None,
             "parallel": s.parallel} for s in servers]


async def _save_servers(servers: list[model_servers.ModelServer]) -> None:
    _servers_in_memory(servers)             # before the first await, as the full save does
    await _store_servers(app.state.db, servers)


def _public_row(servers: list[model_servers.ModelServer], server_id: str) -> dict:
    return model_servers.public_rows([s for s in servers if s.id == server_id])[0]


@app.post("/api/model-servers")
async def add_model_server(body: NewModelServerBody):
    """Add ONE model server — the Settings screen's "＋ Add server" and its save, for a client that
    changes one server (the inline CLI's `/servers add`). Its id is the web's `newServerId`: its
    name's slug, suffixed when taken. The row is always sent WITH that id: sent without one, a row
    at an address already configured would take that server's id, and with it its key. Two servers
    at one address are allowed, as the web allows them. Nothing else is saved; no key is returned."""
    name, base_url = body.name.strip(), body.base_url.strip()
    if not name or not base_url:
        return JSONResponse({"ok": False, "error": "A server needs a name and an address"},
                            status_code=400)
    previous = model_servers.servers_from_settings(LLM_SETTINGS)
    sid = model_servers._unique(model_servers.slug(name) or "server", {s.id for s in previous})
    rows = _kept_rows(previous) + [{"id": sid, "name": name, "base_url": base_url,
                                    "api_key": body.api_key or "", "parallel": body.parallel}]
    servers = model_servers.normalize(rows, previous)
    await _save_servers(servers)
    return {"ok": True, "server": _public_row(servers, sid), "warnings": []}


@app.put("/api/model-servers/{server_id}")
async def edit_model_server(server_id: str, body: ModelServerEditBody):
    """Change ONE model server's name, address, key or parallel calls — only the fields sent. Every
    other server is sent with its id and no key, so each keeps its own. Editing the primary moves
    the top-level `base_url`/`api_key`, as the full save does. No key is returned."""
    previous = model_servers.servers_from_settings(LLM_SETTINGS)
    if not any(s.id == server_id for s in previous):
        return JSONResponse({"ok": False, "error": f"No model server {server_id!r}"},
                            status_code=404)
    rows = _kept_rows(previous)
    row = next(r for r in rows if r["id"] == server_id)
    for field in ("name", "base_url"):
        value = getattr(body, field)
        if value is not None:
            if not value.strip():
                return JSONResponse({"ok": False, "error": "A server needs a name and an address"},
                                    status_code=400)
            row[field] = value.strip()
    if body.parallel is not None:
        row["parallel"] = body.parallel
    row["api_key"] = body.api_key               # None/the mask keep it (normalize), "" clears it
    servers = model_servers.normalize(rows, previous)
    await _save_servers(servers)
    return {"ok": True, "server": _public_row(servers, server_id), "warnings": []}


@app.delete("/api/model-servers/{server_id}")
async def remove_model_server(server_id: str):
    """Remove ONE model server. Never the primary — its address and key are the connection (the
    web's `removeServer` refuses it too). A role still naming the server runs on the primary, and
    the answer says so in the full save's words."""
    previous = model_servers.servers_from_settings(LLM_SETTINGS)
    if previous and previous[0].id == server_id:
        return JSONResponse({"ok": False, "error": "The primary server cannot be removed — its "
                             "address and key are the connection"}, status_code=400)
    if not any(s.id == server_id for s in previous):
        return JSONResponse({"ok": False, "error": f"No model server {server_id!r}"},
                            status_code=404)
    servers = model_servers.normalize(
        [r for r in _kept_rows(previous) if r["id"] != server_id], previous)
    await _save_servers(servers)
    warnings = removed_server_warnings(
        servers, {label: str(LLM_SETTINGS.get(field) or "") for label, field in ROLE_LABELS})
    return {"ok": True, "warnings": warnings}


@app.get("/api/model-servers/load")
async def model_servers_load():
    """How many model calls each configured server is serving now (`running`) and how many wait for
    one of its slots (`queued`), with its live `parallel` — one entry per server, in order, zeros
    included. From the in-flight registry (agent/llm.py `llm_load`); asks no model server. A call
    on a server that is no longer configured is not listed.

    Beside the load, how fast each server's model WRITES (agent/llm.py `llm_speed`): `tok_s` is the
    mean writing speed of its last few measured calls (the time after the first token, so reading
    the prompt does not count), `ttft_ms` their mean time to that first token, `model` the latest
    one's model, `samples` how many, `at` the latest one's epoch seconds; `tok_s` is PER STREAM, at
    the latest load (`streams`: the most calls that ran there at once), and `total_tok_s` is the
    server's own: every stream's tokens over the time it was writing in the last minute (null when
    it wrote nothing then). All null (samples 0) until a call has been measured there."""
    from glyph.agent.llm import llm_load, llm_load_by_model, llm_speed
    counts = llm_load()
    model_counts = llm_load_by_model()
    speed = llm_speed()
    out = []
    for s in model_servers.servers_from_settings(LLM_SETTINGS):
        running, queued = counts.get(s.id, (0, 0))
        sp = speed.get(s.id) or {"tok_s": None, "ttft_ms": None, "model": None, "samples": 0,
                                 "at": None, "streams": None, "total_tok_s": None}
        sp_models = sp.get("models") if isinstance(sp.get("models"), dict) else {}
        mc = model_counts.get(s.id, {})
        all_models = list(dict.fromkeys([*mc.keys(), *sp_models.keys(), *s.model_parallel.keys()]))
        model_rows = []
        for mid in all_models:
            mr, mq = mc.get(mid, (0, 0))
            msp = sp_models.get(mid) or {}
            model_rows.append({
                "model": mid,
                "parallel": model_servers.configured_parallel(s, mid),
                "running": mr,
                "queued": mq,
                "tok_s": msp.get("tok_s"),
                "ttft_ms": msp.get("ttft_ms"),
                "streams": msp.get("streams"),
                "total_tok_s": msp.get("total_tok_s"),
                **({"live": True} if msp.get("live") else {}),
            })
        out.append({"id": s.id, "name": s.name, "parallel": model_servers.configured_parallel(s),
                    "running": running, "queued": queued, **sp,
                    **({"model_parallel": dict(s.model_parallel)} if s.model_parallel else {}),
                    **({"model_load": model_rows} if model_rows else {})})
    return {"servers": out}


def _qualify_in_listing(ref: str, servers: list[model_servers.ModelServer],
                        listing: list[model_servers.ServerModels]) -> str:
    if not ref:
        return ""
    sid, model = model_servers.split_ref(ref)
    if not model:
        return ""
    if sid is None:
        sid = next((s.id for s in listing if s.reachable and any(m.id == model for m in s.models)),
                   None)
    if sid is None or not any(s.id == sid for s in servers):
        srv, model, _ = model_servers.resolve_now(ref, servers)
        sid = srv.id
    return f"{sid}{model_servers.SEPARATOR}{model}" if model else ""


@app.get("/api/models/chat")
async def chat_models():
    """Every chat model a session can be pinned to, per server, plus what "Follow Settings" names
    now (qualified, so the picker can say which model that is) for both main and worker roles."""
    servers = model_servers.servers_from_settings(LLM_SETTINGS)
    listing = await model_servers.list_chat_models(servers)
    follow = _qualify_in_listing(model_servers.effective_ref(None, LLM_SETTINGS), servers, listing)
    exec_raw = str(LLM_SETTINGS.get("execution_model") or config.EXECUTION_MODEL or "")
    follow_worker = (_qualify_in_listing(exec_raw, servers, listing)
                     if model_servers.honoured_role(exec_raw, LLM_SETTINGS) else "")
    return {
        "servers": [_dc_asdict(s) for s in listing],
        "follow": {"ref": follow},
        "follow_worker": {"ref": follow_worker},
    }


class RouterLoadBody(BaseModel):
    model: str
    node: str | None = None
    nodes: list[str] | None = None


class RouterUnloadBody(BaseModel):
    model: str


class ModelParallelBody(BaseModel):
    model: str
    #: 1..16 to pin this model's parallel slots on the server; null or <=0 to clear (inherit default).
    parallel: int | None = None


def _configured_server(server_id: str) -> model_servers.ModelServer | None:
    return next((s for s in model_servers.servers_from_settings(LLM_SETTINGS) if s.id == server_id),
                None)


@app.patch("/api/model-servers/{server_id}/model-parallel")
async def patch_server_model_parallel(server_id: str, body: ModelParallelBody):
    """Set or clear a per-model parallel slot override on a configured model server."""
    from dataclasses import replace as _dc_replace
    servers = model_servers.servers_from_settings(LLM_SETTINGS)
    idx = next((i for i, s in enumerate(servers) if s.id == server_id), None)
    if idx is None:
        return JSONResponse({"ok": False, "error": f"No model server {server_id!r}"}, status_code=404)
    mid = model_servers.plain(body.model or "").strip()
    if not mid:
        return JSONResponse({"ok": False, "error": "model is required"}, status_code=400)
    srv = servers[idx]
    mp = dict(srv.model_parallel)
    # Remove any existing entry matching case-insensitively before applying the new value.
    for existing in [k for k in mp if model_servers.plain(k).strip().lower() == mid.lower()]:
        mp.pop(existing, None)
    if body.parallel is not None and int(body.parallel) > 0:
        mp[mid] = model_servers.clamp_parallel(body.parallel)
    updated = _dc_replace(srv, model_parallel=mp)
    new_servers = [*servers[:idx], updated, *servers[idx + 1:]]
    _servers_in_memory(new_servers)
    _db = getattr(app.state, "db", None)
    if _db is not None:
        await _store_servers(_db, new_servers)
    return {
        "ok": True,
        "server_id": updated.id,
        "model": mid,
        "parallel": model_servers.configured_parallel(updated, mid),
        "model_parallel": dict(updated.model_parallel),
        "model_servers": model_servers.public_rows(new_servers),
        "model_servers_version": model_servers.servers_version(new_servers),
    }


@app.get("/api/model-servers/{server_id}/router")
async def get_server_router_status(server_id: str, force: bool = False):
    """Live Slipstream ``/router/status`` for a configured model server (nodes + models + valid
    placements). Non-Slipstream servers return ``{"supported": false, ...}`` with HTTP 200."""
    from glyph import router_control
    server = _configured_server(server_id)
    if server is None:
        return JSONResponse({"ok": False, "error": f"No model server {server_id!r}"}, status_code=404)
    st = await router_control.fetch_router_status(server, force=force)
    return {"server_id": server.id, **st.to_dict()}


@app.post("/api/model-servers/{server_id}/router/load")
async def post_server_router_load(server_id: str, body: RouterLoadBody):
    """Load or move a model on a Slipstream router to a specific node or node list."""
    from glyph import router_control
    server = _configured_server(server_id)
    if server is None:
        return JSONResponse({"ok": False, "error": f"No model server {server_id!r}"}, status_code=404)
    model_id = (body.model or "").strip()
    if not model_id:
        return JSONResponse({"ok": False, "error": "model is required"}, status_code=400)
    nodes = list(body.nodes) if body.nodes else ([body.node] if body.node else None)
    ok, data, status_code = await router_control.load_router_model(server, model_id, nodes)
    if not ok:
        return JSONResponse({"ok": False, "error": str(data)}, status_code=status_code)
    _db = getattr(app.state, "db", None)
    if _db is not None:
        await _db.set_setting("llm_router_node_hints", json.dumps(router_control.export_node_hints()))
    st = await router_control.fetch_router_status(server, force=True)
    return {"ok": True, "result": data, "router": {"server_id": server.id, **st.to_dict()}}


@app.post("/api/model-servers/{server_id}/router/unload")
async def post_server_router_unload(server_id: str, body: RouterUnloadBody):
    """Unload a model from a Slipstream router."""
    from glyph import router_control
    server = _configured_server(server_id)
    if server is None:
        return JSONResponse({"ok": False, "error": f"No model server {server_id!r}"}, status_code=404)
    model_id = (body.model or "").strip()
    if not model_id:
        return JSONResponse({"ok": False, "error": "model is required"}, status_code=400)
    ok, data, status_code = await router_control.unload_router_model(server, model_id)
    if not ok:
        return JSONResponse({"ok": False, "error": str(data)}, status_code=status_code)
    st = await router_control.fetch_router_status(server, force=True)
    return {"ok": True, "result": data, "router": {"server_id": server.id, **st.to_dict()}}


@app.get("/api/model-servers/{server_id}/models")
async def model_server_models(server_id: str):
    """One configured server's models, for the role pickers: the ids and, where the server reports
    it (vLLM's `max_model_len`), each one's window. Bounded at 10 s; a down server is `ok: false`
    with the reason, never a hung request."""
    server = next((s for s in model_servers.servers_from_settings(LLM_SETTINGS) if s.id == server_id),
                  None)
    if server is None:
        return JSONResponse({"ok": False, "error": f"No model server {server_id!r}"}, status_code=404)
    try:
        ids, context = await asyncio.wait_for(model_servers.fetch_models(server, 10.0), timeout=10.0)
    except asyncio.TimeoutError:
        return {"ok": False, "error": f"{server.name} did not answer within 10 s"}
    except Exception as exc:
        return {"ok": False, "error": str(exc) or type(exc).__name__}
    model_servers.LISTER.remember(server, ids)
    efforts = {mid: model_servers.reasoning_efforts_for(server.base_url, mid)
               for mid in ids if model_servers.reasoning_efforts_for(server.base_url, mid)}
    return {"ok": True, "models": ids, "context": context, **({"reasoning_efforts": efforts} if efforts else {})}


@app.get("/api/detect-providers")
async def detect_providers():
    """Probe all non-custom PROVIDER_PRESETS in parallel; never raises."""
    import asyncio

    non_custom = [p for p in PROVIDER_PRESETS if p["id"] != "custom"]

    async def probe(preset: dict) -> dict:
        try:
            models = await asyncio.wait_for(
                _list_models(preset["base_url"]), timeout=2.5
            )
        except Exception:
            models = None
        return {
            "id": preset["id"],
            "name": preset["name"],
            "base_url": preset["base_url"],
            "reachable": models is not None,
            "models": models or [],
        }

    results = await asyncio.gather(*[probe(p) for p in non_custom], return_exceptions=False)
    return {"providers": list(results)}


async def _probe_completion(base_url: str, model: str, api_key: str = "") -> bool:
    """Authoritative readiness check: can this model actually generate? One tiny call."""
    from openai import AsyncOpenAI

    try:
        client = AsyncOpenAI(base_url=base_url, api_key=api_key or "none")
        await client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "ping"}],
            max_tokens=1,
        )
        return True
    except Exception:
        return False


@app.get("/api/model-status")
async def model_status():
    """Check whether the configured model is reachable and loaded — on its own server."""
    _server, model = await _model_server(LLM_SETTINGS.get("model", ""))
    base_url: str = _server.base_url
    api_key: str = _server.api_key

    if not base_url or not model:
        return {"ready": False, "reason": "no_model", "base_url": base_url, "model": model}

    try:
        models = await asyncio.wait_for(_list_models(base_url, api_key), timeout=5.0)
    except asyncio.TimeoutError:
        models = None
    if models is None:
        return {"ready": False, "reason": "unreachable", "base_url": base_url, "model": model}
    if model in models:
        return {"ready": True, "reason": "ok", "base_url": base_url, "model": model}

    # Reachable, but the id isn't enumerated in /v1/models. Some OpenAI-compatible
    # servers accept a model alias they don't list. Don't fail on membership — confirm
    # authoritatively with one tiny completion. Genuinely-wrong model names still fail here.
    try:
        can_generate = await asyncio.wait_for(_probe_completion(base_url, model, api_key), timeout=8.0)
    except asyncio.TimeoutError:
        can_generate = False
    if can_generate:
        return {"ready": True, "reason": "ok", "base_url": base_url, "model": model}
    return {"ready": False, "reason": "model_error", "base_url": base_url, "model": model}


# ---- crons ----------------------------------------------------------------
# A cron is either an interval (the old rows, `interval_seconds`) or a rhythm the person said in
# words — parsed HERE, in code (knowledge/rhythm.py), never by a model and never guessed: words that
# name no frequency are refused with what is missing.
class CronCreate(BaseModel):
    project_id: str = DEFAULT_PROJECT
    task_text: str = ""
    interval_seconds: int = 0
    words: str = ""
    work: str = "task"
    source: str = ""


class CronPatch(BaseModel):
    enabled: bool


class CronParse(BaseModel):
    words: str


def _rhythm_preview(words: str) -> dict:
    """What `words` parse to, with the next three fires in the server's local time — or what is
    missing."""
    from glyph.knowledge.rhythm import Unparsed, local_time, next_fires, parse_rhythm
    tz = local_tz()
    r = parse_rhythm(words, tz=tz)
    if isinstance(r, Unparsed):
        return {"ok": False, "missing": r.missing, "words": words}
    return {"ok": True, "describe": r.describe(), "kind": r.kind, "assumed": list(r.assumed),
            "tz": r.tz, "next_runs": [local_time(t, r.tz) for t in next_fires(r, time.time())],
            "rhythm": r}


def _cron_view(row: dict) -> dict:
    """A cron row plus, for a rhythm, how it reads (the words stay the person's own)."""
    from glyph.knowledge.rhythm import Rhythm, local_time
    out = dict(row)
    sj = (row.get("schedule_json") or "").strip()
    if sj:
        try:
            r = Rhythm.from_json(sj)
            out["describe"] = r.describe()
            if row.get("next_run"):
                out["next_run_local"] = local_time(float(row["next_run"]), r.tz)
        except (ValueError, KeyError, TypeError):
            out["describe"] = "(unreadable schedule)"
    return out


@app.get("/api/crons")
async def list_crons(project_id: str | None = None):
    return [_cron_view(r) for r in await app.state.db.list_crons(project_id)]


@app.post("/api/crons/parse")
async def parse_cron_words(body: CronParse):
    """The panel's live preview: how the words read, the next three runs, or what is missing."""
    out = _rhythm_preview(body.words)
    out.pop("rhythm", None)
    return out


@app.post("/api/crons")
async def create_cron(body: CronCreate):
    from glyph.agent.scheduler import WORK_RUNS
    from glyph.knowledge.rhythm import next_fire
    cid = uuid.uuid4().hex
    if body.work not in WORK_RUNS:
        return JSONResponse({"ok": False, "error": f"unknown work {body.work!r}; one of "
                                                   f"{', '.join(WORK_RUNS)}"}, status_code=400)
    if body.words.strip():
        pv = _rhythm_preview(body.words.strip())
        if not pv["ok"]:
            return JSONResponse({"ok": False, "missing": pv["missing"],
                                 "error": f"the words do not say {pv['missing']}"}, status_code=400)
        r = pv["rhythm"]
        if body.work == "task" and not body.task_text.strip():
            return JSONResponse({"ok": False, "error": "say what task to run"}, status_code=400)
        source = body.source.strip() or f"set on {datetime.now(timezone.utc).strftime('%Y-%m-%d')}"
        await app.state.db.create_cron(cid, body.project_id, body.task_text.strip(),
                                       r.every_seconds, next_fire(r, time.time()),
                                       words=body.words.strip(), schedule_json=r.to_json(),
                                       work=body.work, source=source)
        return {"id": cid, "describe": pv["describe"], "next_runs": pv["next_runs"],
                "assumed": pv["assumed"]}
    if body.interval_seconds <= 0 or not body.task_text:
        return JSONResponse({"ok": False, "error": "give the words for when (or interval_seconds) "
                                                   "and the task"}, status_code=400)
    await app.state.db.create_cron(cid, body.project_id, body.task_text,
                                   body.interval_seconds, time.time() + body.interval_seconds)
    return {"id": cid}


@app.post("/api/crons/{cron_id}/run")
async def run_cron_now(cron_id: str):
    """Run now — the person's decision: one run at once; the schedule is left as it is."""
    cron = await app.state.db.get_cron(cron_id)
    if cron is None:
        return JSONResponse({"ok": False, "error": "no such schedule"}, status_code=404)
    sid = await scheduler.fire(cron, time.time(), reschedule=False)
    return {"ok": True, "session_id": sid}


@app.patch("/api/crons/{cron_id}")
async def patch_cron(cron_id: str, body: CronPatch):
    await app.state.db.set_cron_enabled(cron_id, body.enabled)
    return {"ok": True}


@app.delete("/api/crons/{cron_id}")
async def delete_cron(cron_id: str):
    await app.state.db.delete_cron(cron_id)
    return {"ok": True}


# ---- notifications (inbox) ------------------------------------------------
@app.get("/api/notifications")
async def list_notifications():
    items = await app.state.db.list_notifications()
    return {"items": items, "unread": await app.state.db.unread_count()}


@app.post("/api/notifications/read-all")
async def read_all_notifications():
    await app.state.db.mark_all_notifications_read()
    return {"ok": True}


@app.post("/api/notifications/{nid}/read")
async def read_notification(nid: str):
    await app.state.db.mark_notification_read(nid)
    return {"ok": True}


@app.delete("/api/notifications/{nid}")
async def delete_notification(nid: str):
    await app.state.db.delete_notification(nid)
    return {"ok": True}


# ---- process manager -------------------------------------------------------
@app.get("/api/processes")
async def list_processes():
    return await app.state.process_manager.list()


@app.post("/api/processes/{pid}/stop")
async def stop_process(pid: str):
    return {"ok": await app.state.process_manager.stop(pid)}


@app.get("/api/processes/{pid}/log")
async def process_log(pid: str):
    return await app.state.process_manager.read_log(pid)


@app.delete("/api/processes/{pid}")
async def delete_process(pid: str):
    return {"ok": await app.state.process_manager.delete(pid)}


# ---- overview board -------------------------------------------------------
@app.get("/api/overview")
async def overview():
    db = app.state.db
    snap = await app.state.engine.queue_snapshot()
    running_by_pid: dict = {}
    queued_by_pid: dict = {}
    for i in snap["items"]:
        if i["status"] == "running":
            running_by_pid.setdefault(i["project_id"], []).append(
                {"session_id": i["session_id"], "title": i["title"],
                 "employee_id": i.get("employee_id"), "area_id": i.get("area_id")})
        else:
            queued_by_pid[i["project_id"]] = queued_by_pid.get(i["project_id"], 0) + 1
    # Who needs you, per project: every session with a prompt waiting on the person, counted as the
    # pending endpoint counts it — running or not, on screen or not (C4). Said here only: a running
    # entry carries no count of its own (it used to, and nothing read it).
    needs_by_pid: dict = {}
    for sid in dict.fromkeys(p.get("session_id") for p in approvals.pending()):
        count = await _needs_you(sid) if sid else 0
        sess = await db.get_session(sid) if count else None
        if sess:
            needs_by_pid.setdefault(sess["project_id"], []).append(
                {"session_id": sid, "title": sess.get("title", ""), "count": count})
    projects = []
    for p in await db.list_projects(include_hidden=True):   # a No-project chat runs and waits too
        pid = p["id"]
        projects.append({"id": pid, "name": p["name"],
                         "running": running_by_pid.get(pid, []),
                         "queued": queued_by_pid.get(pid, 0),
                         "needs_you": needs_by_pid.get(pid, []),
                         "root_dir": str(p.get("root_dir") or ""),
                         "session_count": int(p.get("session_count") or 0),
                         "part_count": int(p.get("part_count") or 0)})
    return {"projects": projects, "paused": snap["paused"]}


# ---- auth (login / logout) ------------------------------------------------
class LoginBody(BaseModel):
    username: str
    password: str


_DUMMY_HASH: str | None = None


@app.post("/api/login")
async def login(body: LoginBody, request: Request):
    from glyph.auth import hash_password, verify_password
    global _DUMMY_HASH
    stored = LLM_SETTINGS["auth_password_hash"]
    # PBKDF2 always runs, and off the event loop: a wrong username that skipped it answered ~100 ms
    # sooner (telling which names exist), and the hash blocked every other request while it ran.
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password("glyph-no-such-user")
    ok = await asyncio.to_thread(verify_password, body.password, stored or _DUMMY_HASH)
    if body.username != LLM_SETTINGS["auth_username"] or not stored or not ok:
        return JSONResponse({"ok": False, "error": "incorrect username or password"}, status_code=401)
    token = secrets.token_urlsafe(32)
    exp = int(time.time()) + _SESSION_TTL
    _SESSIONS[token] = exp
    await app.state.db.add_session_token(token, body.username, exp)
    resp = JSONResponse({"ok": True})
    from glyph.phone.proxied import is_proxied
    # Through the phone door the page is https; the cookie must never travel in clear.
    resp.set_cookie("glyph_session", token, httponly=True, samesite="lax",
                    max_age=_SESSION_TTL, path="/", secure=is_proxied(request.scope))
    return resp


@app.post("/api/logout")
async def logout(request: Request):
    token = request.cookies.get("glyph_session")
    if token:
        _SESSIONS.pop(token, None)
        await app.state.db.delete_session_token(token)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("glyph_session", path="/", httponly=True, samesite="lax")
    return resp


# ---- version stamp --------------------------------------------------------
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))


def _head_sha() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=_REPO_ROOT,
                              capture_output=True, text=True, timeout=3).stdout.strip() or "unknown"
    except Exception:
        return "unknown"


#: The commit this process LOADED. `commit` below is read from disk on every call, so on its own it
#: says what is installed, not what is running: a merge after start made it report the new commit
#: while every new route answered 405 (the Changes tab's Discard read "Nothing was discarded").
_LOADED_COMMIT = _head_sha()


def _backend_changed_since(loaded: str, now: str) -> bool:
    """Whether backend code differs between the commit loaded and the one on disk. Only the
    backend counts here: the interface is served from frontend/dist per request, so a restart never
    changes it — whether dist is older than the frontend sources is `ui_stale` (glyph.ui_build)."""
    if "unknown" in (loaded, now) or loaded == now:
        return False
    try:
        out = subprocess.run(["git", "diff", "--name-only", loaded, now, "--", "backend"],
                             cwd=_REPO_ROOT, capture_output=True, text=True, timeout=3)
        return out.returncode == 0 and bool(out.stdout.strip())
    except Exception:
        return False


@app.get("/api/version")
async def version():
    """The git SHA on disk, the dirty flag, the SHA this process loaded, and `stale` — the backend
    code on disk is not the code running, so a restart is owed. `ui_built`/`ui_stale` say the same
    for the served interface: frontend/dist was built from older frontend sources, so a rebuild is
    owed (POST /api/ui/rebuild). Never raises — fail-safe to 'unknown'/False."""
    sha = _head_sha()
    try:
        dirty = bool(subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=_REPO_ROOT, capture_output=True, text=True, timeout=3,
        ).stdout.strip())
    except Exception:
        dirty = False
    from glyph import ui_build
    try:
        ui = await asyncio.to_thread(ui_build.ui_status, _REPO_ROOT)
    except Exception:
        ui = {"ui_built": None, "ui_stale": False}
    return {"commit": sha, "dirty": dirty, "loaded": _LOADED_COMMIT,
            "stale": _backend_changed_since(_LOADED_COMMIT, sha),
            **ui, "ui_rebuilding": _ui_builder().running}


_UI_BUILDER = None


def _ui_builder():
    global _UI_BUILDER
    if _UI_BUILDER is None:
        from glyph.ui_build import UiBuilder
        _UI_BUILDER = UiBuilder(_REPO_ROOT)
    return _UI_BUILDER


@app.get("/api/ui/rebuild")
async def ui_rebuild_status():
    """Where the interface rebuild is: idle | running | done | failed, plus the build's last lines."""
    return _ui_builder().status.view()


@app.post("/api/ui/rebuild")
async def ui_rebuild(request: Request):
    """Rebuild frontend/dist in the background (`npm run build`), then the person reloads.

    Local only: it runs a build tool on this machine, so neither the LAN nor the phone door may start
    it. One at a time — a second click while one runs is refused, not queued."""
    from glyph.auth import peer_is_loopback
    if not peer_is_loopback(request):
        return JSONResponse({"ok": False, "error": "the interface can only be rebuilt locally"},
                            status_code=403)
    builder = _ui_builder()
    if (why := builder.start()) is not None:
        return JSONResponse({**builder.status.view(), "ok": False, "error": why},
                            status_code=409 if builder.running else 400)
    return {"ok": True, **builder.status.view()}


def _trigger_shutdown() -> None:
    """Gracefully stop this server process (triggers FastAPI lifespan shutdown)."""
    import signal
    os.kill(os.getpid(), signal.SIGTERM)


@app.post("/api/shutdown")
async def server_shutdown(request: Request):
    """Stop the local Glyph gateway cleanly. Loopback only — never reachable over LAN or Tailscale."""
    from glyph.auth import peer_is_loopback
    if not peer_is_loopback(request):
        return JSONResponse({"ok": False, "error": "Glyph can only be shut down locally"},
                            status_code=403)
    asyncio.get_running_loop().call_later(0.15, _trigger_shutdown)
    return {"ok": True}


# ---- websocket (broadcast-only) ------------------------------------------
@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket):
    from glyph.auth import peer_is_loopback
    from glyph.phone.proxied import is_proxied
    if ((LLM_SETTINGS["network_access"] or is_proxied(websocket.scope))
            and not peer_is_loopback(websocket)
            and not _valid_session(websocket.cookies.get("glyph_session"))):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    q = hub.register()

    async def writer():
        while True:
            await websocket.send_json(await q.get())

    writer_task = asyncio.create_task(writer())
    try:
        while True:
            await websocket.receive_text()  # client messages ignored; tasks come via REST
    except WebSocketDisconnect:
        pass
    finally:
        hub.unregister(q)
        writer_task.cancel()


# Serve the built frontend over HTTP (avoids file:// CORS issues in Electron).
# Cache policy is the whole point of this subclass: index.html MUST be revalidated on every load
# (else the browser/Electron keeps a stale index.html that points at an old hashed bundle — the
# recurring "I don't get the new version" bug), while the content-hashed /assets/* are immutable
# and safe to cache forever.
class _UIStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        if "text/html" in resp.headers.get("content-type", ""):
            resp.headers["Cache-Control"] = "no-cache, must-revalidate"
        elif path.startswith("assets/"):
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp


_DIST = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
                     "frontend", "dist")
if os.path.isdir(_DIST):
    app.mount("/", _UIStaticFiles(directory=_DIST, html=True), name="ui")


def main():
    import sqlite3
    import uvicorn

    from glyph.portguard import reclaim_and_wait

    # Read the persisted network_access flag and credentials before starting uvicorn
    # so the bind address is correct even before the async lifespan runs.
    _network_on = False
    _has_creds = False
    try:
        from glyph.auth import effective_bind_host
        with sqlite3.connect(config.DB_PATH) as _con:
            def _get(key):
                r = _con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
                return r[0] if r else None
            _network_on = _get("llm_network_access") == "1"
            _username = _get("llm_auth_username")
            _pw_hash = _get("llm_auth_password_hash")
            _has_creds = bool(_username and _pw_hash)
    except Exception:
        pass
    if _network_on and not _has_creds:
        print("Glyph: network access requested but disabled — no password has been set")
    host = effective_bind_host(_network_on, _has_creds, config.SERVER_HOST)

    # A previous Glyph server may still hold the port (orphaned terminal run or a
    # sidecar that outlived its parent) — reclaim it so this restart always wins.
    reclaim_and_wait(config.SERVER_PORT)
    if not os.path.isdir(_DIST):
        print("Glyph: web UI not built yet — run `cd frontend && npm install && npm run build` "
              "(or `./scripts/setup.sh`) to serve the UI at http://"
              f"{host}:{config.SERVER_PORT}")
    uvicorn.run(app, host=host, port=config.SERVER_PORT)


if __name__ == "__main__":
    main()
