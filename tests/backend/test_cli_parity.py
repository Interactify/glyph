from glyph import server
from glyph import cli

from tests.backend.route_listing import app_routes


def _backend_paths():
    paths = set()
    for r in app_routes(server.app):
        for m in r.methods:
            if m in ("GET", "POST", "PATCH", "DELETE", "PUT"):
                paths.add((m, r.path))
    return paths


# Every backend route is EITHER covered by a CLI command OR explicitly UI-only.
# When you add a new route, add it to exactly one of these — the test fails otherwise.
CLI_COVERED = {
    # (METHOD, PATH): "glyph <command>"
    ("GET", "/api/search"): "glyph search",
    ("GET", "/api/queue"): "glyph queue",
    ("GET", "/api/projects"): "glyph projects",
    ("POST", "/api/projects"): "glyph projects new",
    ("PATCH", "/api/projects/{project_id}"): "glyph project role",
    ("GET", "/api/projects/{project_id}/sessions"): "glyph sessions",
    ("POST", "/api/projects/{project_id}/sessions"): "glyph sessions new",
    ("PATCH", "/api/sessions/{session_id}"): "glyph session pin|rename|category|model; "
                                             "glyph (inline) /rename, /pin, /unpin",
    ("DELETE", "/api/sessions/{session_id}"): "glyph session delete; glyph (inline) /delete",
    ("GET", "/api/projects/{project_id}/vars"): "glyph vars",
    ("PUT", "/api/projects/{project_id}/vars"): "glyph vars set",
    ("DELETE", "/api/projects/{project_id}/vars/{key}"): "glyph vars delete",
    ("GET", "/api/sessions/{session_id}/messages"): "glyph messages",
    ("POST", "/api/sessions/{session_id}/stop"): "glyph session stop",
    ("POST", "/api/sessions/{session_id}/compress"): "glyph compress",
    ("POST", "/api/sessions/{session_id}/tasks"): "glyph task; glyph (inline) a message, "
                                                  "/think, /verify, /research",
    ("POST", "/api/sessions/{session_id}/auto-approve"): "glyph (inline) /approve-all",
    ("POST", "/api/sessions/{session_id}/plan-mode"): "glyph (inline) /plan-mode",
    ("GET", "/api/tools"): "glyph tools",
    ("PATCH", "/api/tools"): "glyph tools enable|disable",
    ("GET", "/api/knowledge"): "glyph knowledge",
    ("PATCH", "/api/skills"): "glyph skill enable|disable",
    ("DELETE", "/api/memory"): "glyph memory delete",
    ("PUT", "/api/projects/{project_id}/memory"): "glyph memory on|off",
    ("PUT", "/api/github/repos/{slug}/desk"): "glyph desk <slug> --mode/--scope/--branch/--project",
    ("GET", "/api/github/repos/{slug}/branches"): "glyph desk-branches <slug>",
    ("POST", "/api/github/repos/{slug}/branches"): "glyph desk-branches <slug> --create <name>",
    ("GET", "/api/github/repos/{slug}/hunts"): "glyph desk-hunts <slug>",
    ("GET", "/api/projects/{project_id}/desk"): "glyph desk-status <project_id>",
    ("GET", "/api/projects/{project_id}/desk/history"): "glyph desk-history <project_id>",
    ("GET", "/api/github/status"): "glyph github status",
    ("POST", "/api/github/app/manual"): "glyph github connect <owner> --app-id --key-file",
    ("DELETE", "/api/github/app/{owner}"): "glyph github disconnect <owner>",
    ("GET", "/api/projects/{project_id}/deploy/candidates"): "glyph deploy candidates <pid>",
    ("GET", "/api/projects/{project_id}/deploys"): "glyph deploy list <pid>",
    ("PUT", "/api/projects/{project_id}/deploys"): "glyph deploy confirm <pid> <folder> <command> <url> --parts",
    ("DELETE", "/api/projects/{project_id}/deploys/{deploy_id}"): "glyph deploy remove <pid> <id>",
    ("GET", "/api/projects/{project_id}/beta-accounts"): "glyph deploy accounts <pid>",
    ("POST", "/api/projects/{project_id}/beta-accounts"): "glyph deploy make-accounts <pid> <deploy id>",
    ("GET", "/api/settings"): "glyph settings",
    ("PUT", "/api/settings"): "glyph settings set",
    ("PUT", "/api/settings/appearance"): "glyph (inline) /theme",
    ("GET", "/api/crons"): "glyph cron",
    ("POST", "/api/crons"): "glyph cron add",
    ("PATCH", "/api/crons/{cron_id}"): "glyph cron toggle",
    ("DELETE", "/api/crons/{cron_id}"): "glyph cron delete",
    ("POST", "/api/crons/{cron_id}/run"): "glyph cron run",
    ("GET", "/api/projects/{project_id}/gaps"): "glyph gaps",
    ("POST", "/api/projects/{project_id}/whole/check"): "glyph system check",
    ("POST", "/api/projects/{project_id}/whole/seams"): "glyph system seams",
    ("POST", "/api/projects/{project_id}/whole/order"): "glyph system order",
    ("GET", "/api/projects/{project_id}/whole/order"): "glyph system order --show",
    ("GET", "/api/projects/{project_id}/parts"): "glyph parts",
    ("POST", "/api/projects/{project_id}/parts"): "glyph parts add",
    ("PATCH", "/api/projects/{project_id}/parts/{part_id}"): "glyph parts default",
    ("POST", "/api/projects/{project_id}/parts/link-repos"): "glyph parts link",
    ("DELETE", "/api/projects/{project_id}/parts/{part_id}"): "glyph parts rm",
    ("GET", "/api/projects/{project_id}/integrations"): "glyph integrations",
    ("GET", "/api/projects/{project_id}/picture"): "glyph picture",
    ("POST", "/api/projects/{project_id}/picture/answers"): "glyph picture answer",
    ("DELETE", "/api/projects/{project_id}/picture/answers/{key}"): "glyph picture forget",
    ("POST", "/api/projects/{project_id}/integrations/scan"): "glyph integrations scan",
    ("GET", "/api/projects/{project_id}/parts/{part_id}/orientation"): "glyph orientation",
    ("PUT", "/api/projects/{project_id}/parts/{part_id}/orientation"): "glyph orientation set",
    ("GET", "/api/sessions/{session_id}/delivery"): "glyph deliver",
    ("POST", "/api/sessions/{session_id}/deliver"): "glyph deliver <session> PART; "
                                                    "glyph (inline) /improve",
    # the inline session (plan CLI B2): the task tree and its decisions
    ("GET", "/api/sessions/{session_id}/blueprint"): "glyph (inline) /plan",
    ("GET", "/api/sessions/{session_id}/plan-review"): "glyph (inline) /plan review",
    ("POST", "/api/sessions/{session_id}/run-plan"): "glyph (inline) /plan run",
    ("POST", "/api/sessions/{session_id}/tasks/{node_id}/decompose"): "glyph (inline) /plan split",
    ("POST", "/api/sessions/{session_id}/tasks/{node_id}/reset"): "glyph (inline) /plan reset",
    ("POST", "/api/blocked-tasks/{blocked_id}"): "glyph (inline) /plan blocked",
    ("GET", "/api/sessions/{session_id}/pending"): "glyph (inline) /plan blocked",
    # the Improve board (B2 Task 3); Deliver (PR / merge) and the card's other controls stay UI_ONLY
    ("GET", "/api/projects/{project_id}/improve/proposals"): "glyph (inline) /improve",
    ("POST", "/api/projects/{project_id}/improve/proposals/{proposal_id}/fix"): "glyph (inline) /improve",
    ("POST", "/api/projects/{project_id}/improve/proposals/{proposal_id}/plan"): "glyph (inline) /improve",
    ("POST", "/api/projects/{project_id}/improve/proposals/{proposal_id}/explore"): "glyph (inline) /improve",
    ("POST", "/api/projects/{project_id}/improve/proposals/{proposal_id}/dismiss"): "glyph (inline) /improve",
    ("POST", "/api/projects/{project_id}/improve/proposals/{proposal_id}/defer"): "glyph (inline) /improve",
    # the model per role, and the configured servers (plan CLI B2, Task 4)
    ("PUT", "/api/settings/roles"): "glyph (inline) /model",
    ("GET", "/api/model-servers/{server_id}/models"): "glyph (inline) /model, /servers test",
    # live slot counts (plan CLI B3, Task 1)
    ("GET", "/api/model-servers/load"): "glyph (inline) /servers, the header",
    # adding, editing and removing a model server (plan CLI B3, Task 2)
    ("POST", "/api/model-servers"): "glyph (inline) /servers add",
    ("PUT", "/api/model-servers/{server_id}"): "glyph (inline) /servers edit",
    ("DELETE", "/api/model-servers/{server_id}"): "glyph (inline) /servers remove",
    # branch cards: a sub-agent's branch that did not land (B3 Task 6)
    ("POST", "/api/branch-conflicts/{card_id}"): "glyph (inline) /branches",
    # the board's own controls (B3 Task 5)
    ("POST", "/api/projects/{project_id}/improve/scan"): "glyph (inline) /improve",
    ("POST", "/api/projects/{project_id}/improve/sweep"): "glyph (inline) /improve",
    ("GET", "/api/projects/{project_id}/improve/sweep"): "glyph (inline) /improve",
    ("DELETE", "/api/projects/{project_id}/improve/sweep/{category}"): "glyph (inline) /improve",
    ("POST", "/api/projects/{project_id}/improve/autopilot"): "glyph (inline) /autopilot",
    ("POST", "/api/projects/{project_id}/improve/autopilot/commit"): "glyph (inline) /autopilot",
    ("POST", "/api/projects/{project_id}/improve/autopilot/delivery"): "glyph (inline) /autopilot",
    ("GET", "/api/projects/{project_id}/improve/autopilot/diff"): "glyph (inline) /autopilot",
    ("POST", "/api/projects/{project_id}/improve/autopilot/merge"): "glyph (inline) /autopilot",
    ("POST", "/api/projects/{project_id}/improve/autopilot/pr"): "glyph (inline) /autopilot",
    # Improve delivery and "Your tasks" (B3 Task 4)
    ("POST", "/api/projects/{project_id}/improve/proposals/{proposal_id}/merge"): "glyph (inline) /improve",
    ("POST", "/api/projects/{project_id}/improve/proposals/{proposal_id}/pr"): "glyph (inline) /improve",
    ("POST", "/api/projects/{project_id}/improve/proposals/{proposal_id}/merge-pr"): "glyph (inline) /improve",
    ("GET", "/api/projects/{project_id}/improve/session-tasks"): "glyph (inline) /improve",
    # the rest of an Improve card: its menu, and an initiative's Build / Accept / Reject (B3 Task 3)
    ("POST", "/api/projects/{project_id}/improve/proposals/{proposal_id}/review"): "glyph (inline) /improve",
    ("POST", "/api/projects/{project_id}/improve/proposals/{proposal_id}/fix-findings"): "glyph (inline) /improve",
    ("POST", "/api/projects/{project_id}/improve/proposals/{proposal_id}/takeover"): "glyph (inline) /improve",
    ("POST", "/api/projects/{project_id}/improve/proposals/{proposal_id}/requeue"): "glyph (inline) /improve",
    ("POST", "/api/projects/{project_id}/improve/proposals/{proposal_id}/issue"): "glyph (inline) /improve",
    ("GET", "/api/projects/{project_id}/improve/proposals/{proposal_id}/diff"): "glyph (inline) /improve",
    ("POST", "/api/projects/{project_id}/improve/proposals/{proposal_id}/build"): "glyph (inline) /improve",
    ("POST", "/api/projects/{project_id}/improve/proposals/{proposal_id}/accept"): "glyph (inline) /improve",
    ("POST", "/api/projects/{project_id}/improve/proposals/{proposal_id}/reject"): "glyph (inline) /improve",
}
UI_ONLY = {
    # (METHOD, PATH): "reason it's UI/interactive-only or internal"
    ("POST", "/api/crons/parse"): "UI: the schedules panel's live preview of the words as they are typed; `glyph cron add --when` gets the same parse in its answer",
    ("GET", "/api/models/chat"): "UI: the per-conversation model picker's listing; the CLI validates a choice through `glyph session model`, which the server checks against it",
    ("GET", "/health"): "internal healthcheck (used by server_up())",
    ("GET", "/docs"): "FastAPI auto-generated Swagger docs page",
    ("GET", "/docs/oauth2-redirect"): "FastAPI auto-generated OAuth2 redirect page",
    ("GET", "/openapi.json"): "FastAPI auto-generated OpenAPI schema",
    ("GET", "/redoc"): "FastAPI auto-generated ReDoc docs page",
    # interactive / UI-resolved flows
    ("DELETE", "/api/projects/{project_id}"): "UI: project deletion button in the projects list",
    ("POST", "/api/projects/{project_id}/reset"): "UI: 'Reset' button in the project settings — forget what Glyph learned",
    ("POST", "/api/projects/{project_id}/improve/reset"): "UI: 'Reset board' button in the Improve panel's manual actions — the narrow sibling of the project reset above, which empties the whole project directory",
    ("DELETE", "/api/projects/{project_id}/parts/{part_id}/orientation"): "UI: 'Forget' button on the orientation card — targeted per-part undo",
    ("POST", "/api/approvals/{approval_id}"): "interactive approval resolve — answered in the app/chat UI",
    ("POST", "/api/clarify/{clarify_id}"): "interactive clarify resolve — answered in the app/chat UI",
    ("POST", "/api/escalations/{escalation_id}"): "interactive verify-escalation resolve (retry/override/stop) — answered in the app UI",
    ("POST", "/api/passwords/{password_id}"): "interactive sudo-password resolve — typed into a masked field in the app UI",
    # message-history editing primitives the chat UI drives directly
    ("POST", "/api/sessions/{session_id}/truncate"): "UI: edit/retry from a message in the chat transcript",
    ("POST", "/api/sessions/{session_id}/branch"): "UI: branch a conversation from a message in the chat transcript",
    ("POST", "/api/sessions/{session_id}/undo"): "UI: one-click undo of a task's changes from the diff card",
    ("POST", "/api/sessions/{session_id}/left-running/{message_id}"): "UI: the Stop / Leave running answer on the card for programs a run left running",
    ("GET", "/api/projects/{project_id}/source-control/diff"): "UI: the Changes tab shows one uncommitted file's change; `git diff` is the terminal's own",
    ("POST", "/api/projects/{project_id}/source-control/suggest"): "UI: the Changes tab's Suggest message button",
    ("GET", "/api/global-saved"): "UI: all-time token/cost-saved meter in the status bar",
    # knowledge-authoring done in the app's knowledge panel
    ("PUT", "/api/skills"): "UI: skill authoring/editing in the knowledge panel",
    ("PUT", "/api/memory"): "UI: memory fact editing in the knowledge panel",
    ("DELETE", "/api/skills"): "UI: skill deletion in the knowledge panel",
    ("GET", "/api/skills/archived"): "UI: archived skills list in the knowledge panel",
    ("POST", "/api/skills/restore"): "UI: restore archived skill in the knowledge panel",
    # provider probe powering the settings dropdown / 'Test connection'
    ("GET", "/api/models"): "settings-screen provider probe / connection test",
    ("POST", "/api/models"): "settings-screen provider probe / connection test (key in the body)",
    # queue control — driven from the UI queue rail (pause/resume toggle, drag-to-reorder)
    ("POST", "/api/queue/pause"): "UI: pause the engine queue from the queue rail",
    ("POST", "/api/queue/resume"): "UI: resume the engine queue from the queue rail",
    ("POST", "/api/sessions/{session_id}/pause-after-task"):
        "UI: armed from the plan panel while watching a run; the queue rail's own pause is the CLI-shaped one",
    ("DELETE", "/api/sessions/{session_id}/pause-after-task"):
        "UI: the same toggle, disarmed",
    ("POST", "/api/queue/move"): "UI: reorder queue items via drag-to-reorder in the queue rail",
    ("POST", "/api/queue/remove"): "UI: remove a queued item from the queue page",
    ("GET", "/api/notifications"): "UI: inbox list",
    ("POST", "/api/notifications/{nid}/read"): "UI: mark a notification read",
    ("POST", "/api/notifications/read-all"): "UI: mark all notifications read",
    ("DELETE", "/api/notifications/{nid}"): "UI: dismiss a notification",
    ("GET", "/api/overview"): "UI: cross-company overview board",
    ("GET", "/api/processes"): "UI: running/started background processes in the Processer tab",
    ("POST", "/api/processes/{pid}/stop"): "UI: stop a background process from the Processer tab",
    ("GET", "/api/processes/{pid}/log"): "UI: view a background process's log in the Processer tab",
    ("DELETE", "/api/processes/{pid}"): "UI: dismiss a finished process from the Processer tab",
    ("GET", "/api/sessions/{session_id}/delegations"): "UI: delegation tree in the execution session",
    ("GET", "/api/delegations/{delegation_id}/events"): "UI: drill into a sub-agent's transcript",
    ("GET", "/api/delegations/{delegation_id}/behaviours"): "UI: which behaviours spoke in a sub-agent's run",
    ("GET", "/api/behaviours"): "UI: the context bill's Behaviours section (catalogue, cost, bundle)",
    ("GET", "/api/plugins"): "UI: the context bill's Plugins section (active/inactive, price, why not)",
    ("GET", "/api/sessions/{session_id}/timeline"): "UI: rehydrate the rich conversation view on session reopen",
    ("GET", "/api/sessions/{session_id}/live"): "UI: join a running session — timeline plus the unwritten tail as one read",
    # the phone door and push notifications: Settings and the browser's own subscription/presence
    ("DELETE", "/api/push/subscriptions/{sub_id}"): "UI: Settings removes a phone",
    ("GET", "/api/phone"): "UI: Settings reads the phone door's state",
    ("GET", "/api/phone/qr.svg"): "UI: the QR code shown in Settings",
    ("GET", "/api/push/public-key"): "UI: the browser's own push subscription",
    ("GET", "/api/push/subscriptions"): "UI: Settings lists the phones",
    ("PATCH", "/api/push/subscriptions/{sub_id}"): "UI: Settings renames a phone / sets its switches",
    ("POST", "/api/phone/disable"): "UI: Settings closes the phone door (loopback-only)",
    ("POST", "/api/phone/enable"): "UI: Settings opens the phone door (loopback-only)",
    ("POST", "/api/presence"): "UI: the browser tab says which session it is looking at",
    ("POST", "/api/push/subscribe"): "UI: the browser's own push subscription",
    ("POST", "/api/push/subscriptions/{sub_id}/test"): "UI: Settings' Send test button",
    ("GET", "/api/llm-queue"): "UI: live view of in-flight model calls (queued → running)",
    ("GET", "/api/mcp/servers"): "UI: MCP integrations panel — list servers + health",
    ("POST", "/api/mcp/servers"): "UI: MCP integrations panel — add a server",
    ("PUT", "/api/mcp/servers/{name}"): "UI: MCP integrations panel — edit a server",
    ("DELETE", "/api/mcp/servers/{name}"): "UI: MCP integrations panel — remove a server",
    ("POST", "/api/mcp/import"): "UI: MCP integrations panel — import mcp.json",
    ("POST", "/api/mcp/servers/{name}/reconnect"): "UI: MCP integrations panel — reconnect a server",
    ("POST", "/api/mcp/servers/{name}/connect"): "UI: MCP integrations panel — start an OAuth connect",
    ("GET", "/api/mcp/oauth/callback"): "UI: MCP OAuth redirect target (browser round-trip)",
    ("GET", "/api/mcp/servers/{name}/tools"): "UI: MCP integrations panel — list a server's tools",
    ("PUT", "/api/github/token"): "UI: GitHub integrations panel — set the bot PAT",
    ("POST", "/api/github/app/manifest"): "UI: Repos — Connect GitHub posts the manifest to GitHub "
                                          "(a browser flow; `glyph github connect` points there)",
    ("GET", "/api/github/app/created"): "GitHub's browser callback after Create (no client calls it)",
    ("GET", "/api/github/app/installed"): "GitHub's browser callback after Install (no client calls it)",
    ("GET", "/api/github/repos"): "UI: GitHub integrations panel — list connected repos",
    ("POST", "/api/github/repos"): "UI: GitHub integrations panel — connect a repo",
    ("DELETE", "/api/github/repos/{slug}"): "UI: GitHub integrations panel — disconnect a repo",
    ("PUT", "/api/github/repos/{slug}/autonomy"): "UI: GitHub integrations panel — change a repo's autonomy level",
    ("GET", "/api/github/repos/{slug}/issues"): "UI: GitHub integrations panel — list a repo's issues",
    ("POST", "/api/github/repos/{slug}/issues/{number}/{action}"): "UI: GitHub integrations panel — Triage/Comment/Fix an issue",
    ("GET", "/api/github/repos/{slug}/pulls"): "UI: GitHub integrations panel — list a repo's pull requests",
    ("POST", "/api/github/repos/{slug}/pulls/{number}/{action}"): "UI: GitHub integrations panel — Review/Comment a PR",
    ("POST", "/api/github/repos/{slug}/review"): "UI: GitHub integrations panel — proactive codebase review",
    ("POST", "/api/github/repos/{slug}/sync"): "UI: GitHub integrations panel — manual sync button",
    ("GET", "/api/sessions/{session_id}/screenshots"): "UI: the screenshot gallery's own read — the timeline no longer carries a sub-agent's tool rows",
    ("GET", "/api/sessions/{session_id}/screenshots/{tool_id}.png"): "UI: serve a persisted browser screenshot",
    ("GET", "/api/sessions/{session_id}/scope"): "UI: scope panel in the session view",
    ("PUT", "/api/auth/credentials"): "UI: set username/password in the network-access settings panel",
    ("PUT", "/api/auth/network"): "UI: enable/disable network-access in the settings panel",
    ("GET", "/api/auth/status"): "UI: auth status check used by the frontend to gate network-access UI",
    ("POST", "/api/login"): "UI: login form in the network-access gate page",
    ("POST", "/api/logout"): "UI: logout button in the network-access settings panel",
    ("GET", "/api/version"): "UI: version stamp shown in the Settings panel footer",
    ("POST", "/api/ui/rebuild"): "UI: the 'interface is older than the code' banner's Rebuild button; `glyph serve` rebuilds a stale interface itself before starting",
    ("GET", "/api/ui/rebuild"): "UI: the same banner following the rebuild it started",
    ("POST", "/api/shutdown"): "UI: TopBar Quit button (local-only; CLI uses `glyph stop`)",
    # In-app folder browser (used when running in a plain browser without Electron)
    ("GET", "/api/fs/dirs"): "UI: FolderPickerDialog lists subdirectories on the local machine",
    ("POST", "/api/fs/mkdir"): "UI: FolderPickerDialog creates a new folder",
    # Living Plan tab (per-session rolling-wave milestones and tasks)
    ("GET", "/api/sessions/{session_id}/plan"): "UI: LivingPlanPanel reads the session plan",
    ("PUT", "/api/sessions/{session_id}/plan"): "UI: LivingPlanPanel saves inline edits and pause toggle",
    ("DELETE", "/api/sessions/{session_id}/plan"): "UI: LivingPlanPanel Clear button",
    ("POST", "/api/sessions/{session_id}/plan/start"): "UI: LivingPlanPanel Approve & start button",
    # Slipstream router node/placement control popover (only shown for routers supporting /router/status)
    ("GET", "/api/model-servers/{server_id}/router"): "UI: RouterNodesPanel reads live router node & model placement",
    ("POST", "/api/model-servers/{server_id}/router/load"): "UI: RouterNodesPanel Load / Move model action",
    ("POST", "/api/model-servers/{server_id}/router/unload"): "UI: RouterNodesPanel Unload model action",
    # The digest of the night (phase 6): the Improve tab's "Since …" section reads it, and opening
    # the tab marks it seen. The morning notification is the inbox's, which the CLI already lists.
    ("GET", "/api/projects/{project_id}/digest"): "UI: Improve tab — the 'Since …' digest section",
    ("POST", "/api/projects/{project_id}/digest/seen"): "UI: Improve tab — opening it marks the digest seen",
    # Image generation — local model setup, driven from the Settings panel's Images section
    ("GET", "/api/video/status"): "UI: the video tool's status line and the Stop-able 'rendering' banner",
    ("GET", "/api/sessions/{session_id}/videos/{tool_id}.mp4"): "UI: serve a session's own copy of a video to the player, with byte ranges",
    ("GET", "/api/images/status"): "UI: Settings panel Images section — which image model on which server",
    ("GET", "/api/computer/status"): "UI: Settings → Computer use — install state and the two macOS permissions; the status bar's operating line on refresh",
    ("GET", "/api/computer/install/plan"): "UI: Settings → Computer use — what Install will fetch, shown in its dialog",
    ("POST", "/api/computer/install"): "UI: Settings → Computer use — Install Cua Driver (the only way an install starts, after the dialog)",
    ("POST", "/api/computer/permissions/request"): "UI: Settings → Computer use — Show the macOS prompts",
    # onboarding — provider auto-detect + model readiness used by the setup wizard
    ("GET", "/api/detect-providers"): "UI: onboarding wizard probes installed providers",
    ("GET", "/api/model-status"): "UI: onboarding wizard / settings header shows model readiness",
    ("GET", "/api/projects/{project_id}/components"): "UI: Components tab — the flat boundary map + its validation report",
    ("POST", "/api/projects/{project_id}/components"): "UI: Components tab — draw a new boundary",
    ("PATCH", "/api/projects/{project_id}/components/{comp_id}"): "UI: Components tab — edit a boundary / declare a dependency",
    ("DELETE", "/api/projects/{project_id}/components/{comp_id}"): "UI: Components tab — remove a boundary",
    ("GET", "/api/projects/{project_id}/components/{comp_id}/contract"): "UI: Components tab — a component's derived public interface",
    ("GET", "/api/projects/{project_id}/components/audit"): "UI: Components tab — split/merge proposals with their evidence",
    ("POST", "/api/sessions/{session_id}/scope/draft"): "UI: New project flow — draft the scope from the description",
    ("PATCH", "/api/sessions/{session_id}/scope/{dimension}"): "UI: New project flow — correct one scope line",
    # Dev environment — tmux-run services for a project, driven from the project's Dev environment tab
    ("GET", "/api/projects/{project_id}/devenv"): "UI: Dev environment tab — the resolved plan",
    ("POST", "/api/projects/{project_id}/devenv/start"): "UI: Dev environment tab — Start",
    ("POST", "/api/projects/{project_id}/devenv/stop"): "UI: Dev environment tab — Stop",
    ("GET", "/api/projects/{project_id}/devenv/services/{name}/output"): "UI: Dev environment tab — pane output",
    ("POST", "/api/projects/{project_id}/devenv/readme"): "UI: Dev environment tab — verify/write the README section",
    # Improve loop — proposals board + autopilot, driven from the project's Improve tab
    ("PATCH", "/api/projects/{project_id}/improve/config"): "UI: Improve tab — per-category autonomy config",
    ("POST", "/api/projects/{project_id}/improve/audit"): "UI: Improve tab — self-run product audit (links/SEO/a11y/weight)",
    ("POST", "/api/projects/{project_id}/improve/usertest"): "UI: Improve tab — test the product as a user (interactive QA session)",
    ("GET", "/api/projects/{project_id}/gauntlet"): "UI: Improve tab — read the gauntlet quality bar",
    ("PUT", "/api/projects/{project_id}/gauntlet"): "UI: Improve tab — configure the gauntlet loop",
    ("POST", "/api/projects/{project_id}/gauntlet/reference"): "UI: Improve tab — capture the quality reference",
    ("POST", "/api/projects/{project_id}/improve/uxwalk"): "UI: Improve tab — walk the site's routes + visually review each (deeper UX sensing)",
    ("GET", "/api/projects/{project_id}/journeys"): "UI: Improve tab — read the browser-journey switch",
    ("PUT", "/api/projects/{project_id}/journeys"): "UI: Improve tab — let the shift drive the declared journeys, and say on which surface",
    ("POST", "/api/projects/{project_id}/journeys/run"): "UI: Improve tab — drive .glyph/journeys/*.yaml now and report what each part did",
    ("POST", "/api/projects/{project_id}/observe/run"): "UI: Improve tab — run one declared journey twice and record what both runs did",
    ("POST", "/api/projects/{project_id}/improve/review"): "UI: Improve tab — Review an area button",
    ("POST", "/api/projects/{project_id}/improve/research"): "UI: Improve tab — Research an area button",
    ("POST", "/api/projects/{project_id}/improve/design-review"): "UI: Improve tab — visual Design review button",
    ("POST", "/api/projects/{project_id}/improve/fix-all"): "UI: Improve tab — Fix all button",
    ("POST", "/api/projects/{project_id}/improve/initiatives"): "UI: Improve tab — Find goal-gap initiatives",
    ("POST", "/api/projects/{project_id}/improve/proposals/{proposal_id}/preview"): "UI: Improve tab — (re)capture initiative screenshots",
    ("GET", "/api/projects/{project_id}/improve/proposals/{proposal_id}/shot/{label}.png"): "UI: Improve tab — serve a persisted initiative screenshot",
    ("POST", "/api/projects/{project_id}/improve/autopilot/categories"): "UI: Improve tab — autopilot category checkboxes",
    ("POST", "/api/projects/{project_id}/improve/autopilot/work-branch/release"): "UI: Improve tab — open the release PR from the working line into each default branch",
    ("GET", "/api/projects/{project_id}/improve/autopilot/work-branch"): "UI: Improve tab — which branch the shift works on, and how far it is ahead",
    ("POST", "/api/projects/{project_id}/improve/autopilot/work-branch"): "UI: Improve tab — choose (or create) the branch the shift works on",
    # The source-control bar. UI-only in the strongest sense the list has: a person at a terminal
    # already has `git status`, `git commit`, `git push` and `git stash`, and a `glyph git commit`
    # would be a worse one of each. The bar exists precisely FOR the moments there is no terminal —
    # the observed case is uncommitted changes an agent left while the person was away from the
    # machine — so a CLI twin would be dead weight, not parity.
    ("GET", "/api/projects/{project_id}/source-control"): "UI: source-control bar — what each repository has waiting",
    ("POST", "/api/projects/{project_id}/source-control/commit"): "UI: source-control bar — commit, and start nothing",
    ("POST", "/api/projects/{project_id}/source-control/push"): "UI: source-control bar — push the branch to its upstream",
    ("POST", "/api/projects/{project_id}/source-control/publish"): "UI: source-control bar — put a branch that has never been pushed on the remote (`git push -u origin <branch>` for someone with no terminal)",
    ("POST", "/api/projects/{project_id}/source-control/set-aside"): "UI: source-control bar — stash the changes (recoverable) instead of discarding them",
    ("POST", "/api/projects/{project_id}/source-control/discard"): "UI: Changes tab — discard the picked files' changes, kept aside so Put back brings them back",
    ("POST", "/api/projects/{project_id}/source-control/merge"): "UI: Changes tab — merge the checked-out branch into the default branch (a PR merged on GitHub, or a local fast-forward), after a confirmation naming both",
    ("POST", "/api/projects/{project_id}/source-control/put-back"): "UI: source-control bar — put a set-aside of your own back in the tree (`git stash pop` for someone with no terminal)",
    ("GET", "/api/projects/{project_id}/steward"): "UI: Steward panel — read the charter + cadence + running state",
    ("PUT", "/api/projects/{project_id}/steward"): "UI: Steward panel — enable + set cadence/charter",
    ("POST", "/api/projects/{project_id}/steward/charter/recover"): "UI: Improve tab — rescue a finished charter from a session that didn't save it",
    ("POST", "/api/projects/{project_id}/steward/charter/define"): "UI: Steward panel — Define charter (interview+research session)",
    # the open chats sidebar: one list across projects, and the Done view (`glyph sessions` lists a
    # project's chats; done/reopen is web-only by design)
    ("GET", "/api/sessions"): "UI: sidebar — open chats across projects, and the Done view",
    # chat composer attachments
    ("POST", "/api/sessions/{session_id}/attachments"): "UI: attach a file/image in the chat composer",
    # surfaces + accounts — a project's named URLs and dev-environment sign-ins
    ("GET", "/api/projects/{project_id}/surfaces"): "UI: project settings — surfaces + accounts panel",
    ("PUT", "/api/projects/{project_id}/surfaces"): "UI: project settings — edit surfaces + accounts",
}


def test_every_backend_route_is_covered_or_ui_only():
    uncovered = _backend_paths() - set(CLI_COVERED) - set(UI_ONLY)
    assert not uncovered, f"Backend routes with no CLI command and not marked UI-only: {sorted(uncovered)}"


def test_no_route_double_classified():
    overlap = set(CLI_COVERED) & set(UI_ONLY)
    assert not overlap, f"Routes classified as BOTH CLI-covered and UI-only: {sorted(overlap)}"


def test_classifications_reference_real_routes():
    real = _backend_paths()
    stale = (set(CLI_COVERED) | set(UI_ONLY)) - real
    assert not stale, f"Classified routes that no longer exist on the backend: {sorted(stale)}"
