// REST client for the Glyph backend.
import type { BlueprintNode, PlanRecord } from './blueprintTree'
import type { ProjectSpecData, ScopeDimension, ScopeLedger } from './scopeProgress'
import type { DevPreview, DevReadme, DevService } from './devenvView'
import { apiBase } from './origin'
import type { LeftResult, LeftState, ServerEvent, Stamp } from './events'

const API = apiBase(import.meta.env.VITE_API_URL)

// Central fetch wrapper — always sends the glyph_session cookie.
// On 401, signal the auth store so the login page can be shown.
const apiFetch: typeof fetch = async (input, init) => {
  const res = await fetch(input, { credentials: 'include', ...init })
  if (res.status === 401) {
    // Lazy import to avoid circular dependency (auth store → api → auth store)
    const { useAuth } = await import('../store/auth')
    useAuth.getState().requireLogin()
  }
  return res
}

const json = (method: string, body: unknown) => ({
  method,
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
})

export type FsDirEntry = { name: string; path: string }
export type FsDirsResponse = { path: string; parent: string | null; home: string; dirs: FsDirEntry[] }
export type Project = { id: string; name: string; role: string; root_dir?: string; preview_url?: string; goal?: string; session_count?: number; part_count?: number; reasoning_effort?: string; desk_worker_model?: string; desk_tester_model?: string; desk_start_containers?: number | boolean }
/** The id of the hidden project that holds chats started outside any project. */
export const NO_PROJECT_ID = 'no-project'
export type Session = {
  id: string
  project_id: string
  title: string
  status: string
  pinned: number
  category?: string | null
  auto_approve?: number
  plan_mode?: number
  working_dir?: string
  /** The model this conversation runs on, as "<server>::<model>"; '' follows Settings. */
  model?: string
  /** Sub-agent / worker model, as "<server>::<model>"; '' follows Settings, 'same' matches main. */
  worker_model?: string
  /** Optional thinking depth override for workers; '' inherits Settings/orchestrator. */
  worker_reasoning_effort?: string
  /** How many prompts wait on the person in this session (clarify, approval, password, blocked
   *  task, verify escalation, branch conflict) — the server's count when the list was read. Kept
   *  current, for every project's sessions, in store/needsYou.ts `useWaiting`. */
  needs_you?: number
}
/** A chat in the cross-project open list: the session plus the project it belongs to. */
export type OpenChat = Session & { project_name: string; project_hidden: number; listed_at?: string | null; done_at?: string | null; updated_at?: string }
export type LivingPlanTask = {
  id: string
  title: string
  status: 'todo' | 'in_progress' | 'done' | 'skipped'
  notes: string
}
export type LivingPlanMilestone = {
  id: string
  title: string
  verify: string
  status: 'todo' | 'in_progress' | 'done'
  tasks: LivingPlanTask[]
}
export type LivingPlanStats = {
  milestones_total: number
  milestones_done: number
  tasks_total: number
  tasks_done: number
  active_milestone_id: string | null
  active_milestone_title: string | null
  all_done: boolean
}
export type LivingPlan = {
  goal: string
  out_of_scope: string[]
  milestones: LivingPlanMilestone[]
  approved: boolean
  pause_between_milestones: boolean
  updated_at: number
  stats?: LivingPlanStats
}
export type RouterNode = {
  name: string
  held_gb: number
  capacity_gb: number
  mem_available_gb: number | null
}
export type RouterPlacement = {
  nodes: string[]
  mem_gb: number | null
}
export type RouterModel = {
  id: string
  state: 'ready' | 'loading' | 'stopped' | 'stopping' | 'failed' | string
  nodes: string[]
  mem_gb: number | null
  placements: RouterPlacement[]
  active?: number | null
  error?: string | null
}
export type RouterStatus = {
  server_id?: string
  supported: boolean
  reachable: boolean
  nodes: Record<string, RouterNode>
  models: RouterModel[]
  error?: string
}
export type ChatModel = {
  id: string; ref: string
  status: 'ready' | 'loading' | 'stopped' | null
  context: number | null
  concurrent_with_video: boolean | null
  nodes?: string[]
  placements?: RouterPlacement[]
  mem_gb?: number | null
  reasoning_efforts?: string[]
}
export type ChatServer = {
  id: string; name: string; reachable: boolean; models: ChatModel[]
  router_nodes?: Record<string, RouterNode> | null
}
export type ChatModels = {
  servers: ChatServer[]
  follow: { ref: string }
  follow_worker?: { ref: string }
}
export type DbMessage = { id: string; role: string; content: string
  // Set when the row belongs to a sub-agent. Such a row is NOT in the conversation, so
  // anything lining the two lists up by position has to skip it (see store/resolveDbId.ts).
  delegation_id?: string | null }

export type GithubRepo = {
  slug: string; url: string; local_path: string; default_branch: string
  autonomy_level: 'manual' | 'propose' | 'auto'; project_id: string | null
  added_at: string; last_synced_at: string | null
  // The issue desk (github/desk.py): Off by default; the branch it works on; the project it was set in.
  desk_mode?: DeskMode; desk_scope?: 'all' | 'new'; desk_branch?: string; desk_project_id?: string
  /** On Fix issues: Glyph also finds bugs on beta itself and files them (Autopilot). */
  desk_hunt?: number
}
export type DeskMode = 'off' | 'investigate' | 'fix'
// The project's beta deploy (github/desk_deploy.py): scripts Glyph found — read, never run — and the
// ones the person confirmed. Glyph's beta accounts are reported by name only, never a value.
export type DeployCandidate = { folder: string; command: string; label: string; about: string; warning: string
  suggested_url: string; covers: string[] }
export type DeskDeployRow = { id: string; project_id: string; folder: string; command: string; beta_url: string
  fingerprint: string; parts: string[]; state: 'ok' | 'failed'; confirmed_at: number
  /** The script is no longer what was confirmed: Glyph will not run it until it is confirmed again. */
  changed?: boolean }
export type DeployConfirm = { folder: string; command: string; beta_url: string; parts: string[] }
export type DeskHunt = { part: string; last_at: number; result: string }
export type DeskHuntStatus = {
  state: 'running' | 'ready' | 'capped' | 'resting' | 'retry_wait' | 'blocked' | 'off'
  reason: string
  part?: string
  open_found?: number | null
  max_open_found?: number
  next_at?: number | null
  area?: string
  areas_done?: number
  areas_total?: number
}
// What the issue desk saw and does for a project (GET /api/projects/{id}/desk): per repository its
// last pass over GitHub — null until the first one since the server started — and the issues it holds.
export type DeskIssue = {
  number: number; title: string; state: string; since: number | null; session_id: string
  pr_number: number; reason: string; url: string
  /** Why the desk is not moving the issue on (stopped, waiting to deploy, shipped untested) — shown
   *  here, never written in the issue. */
  stopped_why?: string
}
export type DeskSkip = { number: number; title: string; reason: string; url: string }
export type DeskRepoView = {
  slug: string; mode: DeskMode; hunt?: boolean; scope: 'all' | 'new'; branch: string; checked_at: number | null
  ok: boolean | null; error: string; seen: number; issues: DeskIssue[]; skipped: DeskSkip[]
  app?: DeskApp | null
  setup?: DeskSetup | null
  /** Fixes given up in a row, once enough of them made Glyph stop starting new ones; else 0. */
  braked?: number
}
/** How Glyph sets this repository up for its runs: what its files asked for, and what proved it. */
export type DeskSetup = {
  state: 'ready' | 'missing' | 'running'; why: string; versions: { what: string; file: string }[]
  passed: number; failed: number; no_tests: boolean; checks?: string[]; at: number | null; session_id: string
}
// How the app came up for the desk's last run of a repository (memory only on the server).
export type DeskApp = { at: number; url: string; why: string; containers_down?: string[] }
export type DeskView = {
  ok: boolean; poll_seconds: number; error: { at: number; error: string } | null; repos: DeskRepoView[]
  start_containers?: boolean
}
/** One run behind a step: `outcome` is what it reported — a Tester's `passed` or `problems`, `done` for the
 *  rest, `none` when it ended without a report, '' while it runs. */
export type DeskRun = {
  id: string; kind: 'investigate' | 'fix' | 'test_pr' | 'hunt' | 'setup'; live: boolean
  started: number | null; ended: number | null; outcome: 'passed' | 'problems' | 'done' | 'none' | ''; text: string
}
export type DeskHistoryIssue = {
  type: 'issue'; slug: string; number: number; title: string; state: string; mode: DeskMode
  group: 'now' | 'you' | 'merged' | 'closed' | 'off'; at: number; since: number | null; url: string
  pr_number: number; pr_url: string; branch: string; opened_at: number | null; found: boolean; found_in: string
  merged_at: number | null; added: number | null; deleted: number | null; stopped_why: string; runs: DeskRun[]
}
export type DeskHistoryItem = DeskHistoryIssue
  | { type: 'hunt' | 'setup'; slug: string; at: number; area: string; filed: number[]; runs: DeskRun[] }
/** Everything the desk made (GET /api/projects/{id}/desk/history), newest first; `totals` count it all. */
export type DeskHistoryView = {
  ok: boolean; more: number; items: DeskHistoryItem[]
  totals: { found: number; merged: number; now: number; you: number; closed: number; off: number }
}
/** What the person picks: Fix issues is `fix`; Autopilot is `fix` that also finds its own bugs. */
export type DeskChoice = DeskMode | 'autopilot'
export type DeskSetting = { mode: DeskChoice; scope: 'all' | 'new'; branch: string; project_id: string }
export type GithubRun = {
  session_id: string; project_id: string
  status: string  // idle | queued | running | done | error
  action: string | null  // triage | comment | fix
  pr: { number: number | null; url: string } | null
  created_at?: string
}
export type GithubIssue = {
  number: number; title: string; state?: string
  labels?: { name: string }[]; updatedAt?: string
  glyph?: GithubRun | null  // latest Glyph run for this issue (in-progress / done-with-PR / failed)
}
export type GithubPull = {
  number: number; title: string; state?: string
  author?: { login: string }; updatedAt?: string
}
// One way Glyph reaches GitHub, as GitHub answered just now: a GitHub App on an owner, or the
// personal access token. `state` is never 'ok' over a credential GitHub refused.
export type GithubConnection = {
  owner: string; kind: 'app' | 'token'
  state: 'ok' | 'rejected' | 'not_installed' | 'unreachable' | 'none'
  bot_login: string | null; slug?: string; repos?: number | null; install_url?: string; manage_url?: string
}
export type GithubStatus = {
  configured: boolean; bot_login: string | null; gh_available: boolean
  connections?: GithubConnection[]
  repos?: Record<string, 'app' | 'token' | 'none'>   // per repository: which connection reaches it
}

export type LiveSnapshot = {
  running: boolean; epoch: string; seq: number; persisted_upto: number; truncated: boolean
  tail: (ServerEvent & Stamp & { session_id?: string })[]
}
export type JoinSnapshot = { timeline: TimelineItem[]; live: LiveSnapshot }

// One row of a session's persisted timeline (for rehydrating the rich view on reopen).
export type TimelineItem = {
  kind: 'message' | 'tool' | 'delegation'
  id?: string
  at?: string
  seq?: number | null
  // message rows
  role?: string
  content?: string
  reasoning?: string | null
  delegation_id?: string | null  // a note a sub-agent raised (a second opinion's own note)
  // tool rows
  tool?: string
  args_json?: string | null
  result_json?: string | null
  ok?: number
  summary?: string | null
  ms?: number | null
  has_screenshot?: number
  has_video?: number
  // delegation rows — one sub-agent: what it was asked to do, how it ended, what it produced.
  // Its own steps are NOT on the timeline; they load from /delegations/{id}/events on demand.
  task?: string        // the whole prompt the sub-agent was handed (thousands of characters)
  title?: string       // what to call it in the conversation; '' on rows that predate the column
  node_id?: string     // the plan task a sub-agent worked on; '' for one the conversation delegated
  playbook?: string    // the playbook it ran under (research, review, verify, …); '' for a plain one
  branch?: string      // the branch a concurrent turn's writer worked on; '' for one in the checkout
  status?: string
  result?: string
  review_json?: string // a second opinion's outcome (SecondOpinionReview as JSON); '' for any other
  call_id?: string     // the `delegate` call that started it; '' for one nothing called
}
export type ToolInfo = { name: string; description: string; category: string; dangerous: boolean; enabled: boolean }

export type Proposal = {
  id: string; category: string; area: string; title: string; rationale: string
  planned_change: string; tier: string; source: Record<string, unknown>; est_risk: string; status: string
  part?: string
  // WHO found it. Category says what kind of work it is; this says how far to trust the finding
  // before spending an hour on it — a tool measured it, or a model formed an opinion about it.
  found_by?: string
  // Every place this finding was actually seen — the rest of what the review opened, beyond
  // `source`'s single citation. Empty means no place was recorded, never "nothing reads this".
  sites?: { part: string; file: string; line: number; text: string }[]
  // Which one control the card offers, decided by size on the server (improve/dispatch.py
  // path_for): "fix" fits one pull request; "plan" is too large for one and becomes a task tree.
  path?: 'fix' | 'plan'
  // What it serves in the business picture (improve/serves.py): stored, or derived by the server.
  // asked > defect > promise | requirement > cost > idea > none. The quote is always derived.
  serves?: { kind: string; ref: string; quote: string }
}
export type ImproveConfig = Record<string, 'manual' | 'propose' | 'auto'>
export type Autopilot = { state: 'off' | 'running' | 'idle' | 'paused'; fixed: number; failed: number; branch: string; current_id?: string | null; last_error?: string; categories?: string[] | null; delivery?: 'branch' | 'ship'; work_branch?: string }
// One repository's view of the project's working line: whether the branch is there, and how many
// commits it carries that the default branch does not — the size of what is waiting to be tested.
export type WorkBranchPart = { part: string; root: string; exists: boolean; on_remote: boolean; ahead: number; default_branch: string }
// What a refused shift found in a repository's tree, so the refusal can be acted on rather than
// merely read. `message` is derived from the paths, never generated — it is prefilled into a field
// someone is about to press Commit on.
export type Uncommitted = {
  part: string; root: string; files: { code: string; path: string }[]; message: string
}
// One repository as the source-control bar draws it. `branch` is '' exactly when `detached` — the
// bar names the branch on the Commit button, because a commit landing on whatever happened to be
// checked out is how a secrets cleanup ended up on an unrelated feature branch. `ahead` is only
// ever non-zero when there is an `upstream` to be ahead OF, so "level with the remote" and "there
// is no remote" stay distinguishable: they are different offers to make.
export type SourceControlRepo = {
  part: string; root: string; branch: string; detached: boolean
  upstream: string; ahead: number
  // A branch with no upstream cannot be AHEAD of anything, so `ahead` is 0 there and the row used
  // to be absent from the bar entirely — including a branch this very bar had just committed onto.
  // `unpublished` is the count that can be taken without an upstream: commits no remote has. It is
  // only ever non-zero when `remote` names somewhere to publish TO, because without a remote that
  // range is the whole history. Optional, so an older server just shows no publish offer.
  remote?: string; unpublished?: number
  // The commits behind `ahead`/`unpublished`, newest first and capped server-side. What the row
  // shows when it is opened and changed files are not what is holding it open.
  commits?: { sha: string; subject: string }[]
  files: { code: string; path: string }[]; message: string
  // What the PERSON set aside from this bar, still in the stash. It is here because setting work
  // aside empties the tree, and the row that offered the button disappears with the change it took
  // — listed nowhere, the work exists only in `git stash list`, which is the leave-the-app problem
  // the bar exists to remove. A fix run's own bracket is deliberately NOT in this list: that run
  // gives it back itself. Optional so a desktop client pointed at an older server shows no list
  // rather than crashing on one that isn't there.
  /** `discarded`: the files a Discard took ('' for a plain Set aside) */
  set_aside?: { token: string; ref: string; message: string; discarded?: string }[]
  // "<branch> has N commits that aren't in <default> yet" — null for no line (on the default
  // branch, on the project's work line, or nothing ahead). `route` is how the merge happens: a PR
  // merged on GitHub, or a fast-forward of the local default branch. `allowed` false carries the
  // reason in plain words. Optional so an older server shows no line.
  merge?: MergeOffer | null
}
// `default_branch` is the branch it merges INTO — the project's work line when it has one. `sha` is
// the branch head the line was drawn from; the server refuses the merge if it moved since.
// `own_branch`: a Glyph fix branch whose remote copy the push may force-update.
export type MergeOffer = {
  branch: string; sha: string; default_branch: string; is_work_line?: boolean; ahead: number
  route: 'github' | 'local'; allowed: boolean; reason: string; own_branch?: boolean
}
export type AutopilotLogLine = { t: number; text: string; session_id?: string | null; kind?: string }
export type Steward = { enabled: boolean; cadence: string; charter: string; last_shift_at: number; next_shift_at: number; running?: boolean }
export type Gauntlet = { enabled: boolean; reference_kind: string; reference_value: string; tier: string; max_rounds: number; reference_note?: string; reference_shots?: string[] }






// Component boundaries — a FLAT list (there are no sub-components; a component that grows too big
// splits into two siblings). How many a project has is the analysis's answer, not a setting: what
// bounds a task's context is the neighbourhood view it is shown, not the size of the map.
export type Component = {
  id: string; name: string; purpose: string; paths: string[]; generated: string[]
  depends_on: string[]; kind: 'normal' | 'kernel'; contract_hash: string; derived: boolean
  source: 'declared' | 'inferred'
}
export type ComponentValidation = { errors: string[]; warnings: string[]; unassigned: string[] }
export type ComponentFinding = {
  category: string; tool: string; rule_id: string; file: string; line: number | null
  message: string; severity: string
}
export type ComponentCoverage = { checked_files?: number; unchecked_files?: number; unchecked_languages?: string[] }
// One repository's boundary map and the deterministic report on it.
export type ComponentView = {
  components: Component[]; validation?: ComponentValidation
  findings?: ComponentFinding[]; coverage?: ComponentCoverage; count?: number
}
export type ComponentsResponse = Omit<ComponentView, 'components'> & {
  ok: boolean; components?: Component[]; error?: string
  // A project of several repositories: every part's own map, and which part the top-level map (the
  // one the edit routes write) belongs to.
  by_part?: Record<string, ComponentView>; primary_part?: string
}
export type Contract = { component_id: string; symbols: string[]; derived: boolean; notes: string; hash: string }

// The deterministic plan review: errors block Run plan (explicit override allowed), warnings inform.
export type PlanProblem = { code: string; severity: 'error' | 'warning'; message: string; task_id?: string | null; component_id?: string | null }
export type PlanReviewResult = { ok: boolean; problems: PlanProblem[] }

export type Part = {
  id: string; name: string; root_dir: string
  repo_slug: string | null; kind: string; is_default: number
}

export type ScannedRepository = {
  path: string
  relative_path: string
  name: string
  already_part: boolean
  name_conflict: boolean
  nested: boolean
  remote_owner?: string
  remote_slug?: string
  ownership?: 'owned' | 'external' | 'local' | 'unknown'
  recommended?: boolean
}
export type PartScanResult = {
  ok: boolean
  error?: string
  root_dir?: string
  repositories: ScannedRepository[]
  errors: { path: string; message: string }[]
}

// A part's folder already knows its own git remote — nothing typed. `linked` maps part name to the
// slug Glyph derived and registered; `already` was linked on an earlier run (not a failure);
// `no_remote` has no GitHub remote (an ordinary outcome, e.g. a site nobody pushed anywhere yet);
// `missing` means root_dir doesn't exist. Every part the project has ends up in exactly one bucket.
export type LinkReposResult = {
  ok: boolean; error?: string
  linked: Record<string, string>
  already: string[]
  no_remote: string[]
  missing: string[]
}

export type Orientation = {
  part: string
  path_prefixes: { files: string; prefix: string }[]
  build_dirs: string[]
  own_hosts: string[]
  evidence: { path: string; sha: string }[]
  note: string
  source: string
  // False while a diagnostic run is still working through this part — a run that was stopped or
  // died keeps what it verified and is retried, rather than its half-answer looking finished.
  complete?: boolean
}

export type OrientationResponse = {
  ok: boolean; error?: string; orientation: Orientation | null; stale: string[]
  // True when this part is still unexplained only because the last scan spent its budget on other
  // parts, not because it was never scanned. Nothing runs on its own — the next Scan press is what
  // picks the part up.
  deferred?: boolean
}




/** One row of the project's gap list (backend knowledge/gaps.py): what Glyph could not do on its own.
 *  `sentence` is the kind's fixed template, filled with `part`/`subject` — never prose a model wrote. */



// Image generation (docs/superpowers/specs/2026-09-21-image-generation-design.md). `setup` is the
// local model's download state, read off the disk by the server every time; `server` (added once
// the manager exists) is the local server's own state.
/** GET /api/video/status and /api/images/status. `unreachable` names servers that could not be asked
 *  (present only when no server was found): a wrong address is different advice from "no server
 *  offers it". `leftover` (images only): the old local image model's folder, still on disk. */
export type MediaStatusInfo = {
  enabled: boolean
  server: { id: string; name: string } | null
  model: string | null
  exclusive: boolean
  /** The chat models on that server that wait for a render; the others run beside it. */
  waiting_models?: string[]
  rendering: { session_id: string; started_at: number; kind?: 'image' | 'video' } | null
  unreachable?: string[]
  leftover?: { path: string; bytes: number }
}
export type VideoStatus = MediaStatusInfo
export type ImagesStatus = MediaStatusInfo

// Computer use (docs/superpowers/plans/2026-09-25-computer-use.md): Cua Driver's install state, read off
// the disk by the server every time; the two macOS permissions (null = unknown, never granted); and
// which conversation operates which app.
export type ComputerPermissions = { accessibility: boolean | null; screen_recording: boolean | null; source?: string }
export type ComputerStatus = {
  state: 'unsupported' | 'not_installed' | 'installing' | 'installed' | 'failed'
  phase: string
  bytes_done: number
  bytes_total: number
  error: string | null
  installed: { path: string; version: string | null; by_glyph: boolean } | null
  permissions: ComputerPermissions | null
  operating: { session_id: string; app: string }[]
}
export type ComputerInstallPlan =
  | { ok: true; version: string; asset: string; url: string; size: number; sha256: string; checksums_url: string | null; install_to: string }
  | { ok: false; error: string }

/** Where an interface rebuild is (`GET /api/ui/rebuild`). */
export type UiBuild = {
  state: 'idle' | 'running' | 'done' | 'failed'
  started_at: number | null
  finished_at: number | null
  error: string | null
  tail: string[]
}

export const api = {
  async getProjects(): Promise<Project[]> {
    return (await apiFetch(`${API}/api/projects`)).json()
  },
  async search(q: string): Promise<SearchHit[]> {
    return (await apiFetch(`${API}/api/search?q=${encodeURIComponent(q)}`)).json()
  },
  async getQueue(): Promise<{ paused: boolean; items: QueueItem[]; pause_after_task?: string[] }> {
    return (await apiFetch(`${API}/api/queue`)).json()
  },
  async getLlmQueue(): Promise<{ calls: LlmCall[]; speed?: Record<string, ServerSpeed> }> {
    return (await apiFetch(`${API}/api/llm-queue`)).json()
  },
  pauseQueue: async () => (await apiFetch(`${API}/api/queue/pause`, { method: 'POST' })).json(),
  resumeQueue: async () => (await apiFetch(`${API}/api/queue/resume`, { method: 'POST' })).json(),
  videoStatus: async (): Promise<VideoStatus> =>
    (await apiFetch(`${API}/api/video/status`)).json(),
  videoUrl(sessionId: string, toolId: string): string {
    return `${API}/api/sessions/${sessionId}/videos/${toolId}.mp4`
  },
  imagesStatus: async (): Promise<ImagesStatus> =>
    (await apiFetch(`${API}/api/images/status`)).json(),
  computerStatus: async (): Promise<ComputerStatus> =>
    (await apiFetch(`${API}/api/computer/status`)).json(),
  computerInstallPlan: async (): Promise<ComputerInstallPlan> =>
    (await apiFetch(`${API}/api/computer/install/plan`)).json(),
  // The ONE way an install starts: after the person saw the plan; the checksum they saw goes back.
  computerInstall: async (sha256: string): Promise<ComputerStatus> =>
    (await apiFetch(`${API}/api/computer/install`, json('POST', { sha256 }))).json(),
  computerRequestPermissions: async (): Promise<{ ok: boolean; error?: string }> =>
    (await apiFetch(`${API}/api/computer/permissions/request`, { method: 'POST' })).json(),
  moveQueue: async (sessionId: string, direction: 'up' | 'down') =>
    apiFetch(`${API}/api/queue/move`, json('POST', { session_id: sessionId, direction })),
  removeQueue: async (sessionId: string, itemId?: number) =>
    apiFetch(`${API}/api/queue/remove`, json('POST', itemId === undefined
      ? { session_id: sessionId } : { session_id: sessionId, item_id: itemId })),
  async saveSkill(s: { name: string; description: string; body: string; tier: string; project_id: string }) {
    await apiFetch(`${API}/api/skills`, json('PUT', s))
  },
  async editMemory(oldFact: string, newFact: string, tier: string, projectId: string) {
    await apiFetch(`${API}/api/memory`, json('PUT', {
      old_fact: oldFact, new_fact: newFact, tier, project_id: projectId,
    }))
  },
  async listFsDirs(path = '', opts?: { showHidden?: boolean; fallback?: boolean }): Promise<FsDirsResponse> {
    const q = new URLSearchParams()
    if (path) q.set('path', path)
    if (opts?.showHidden) q.set('show_hidden', '1')
    if (opts?.fallback) q.set('fallback', '1')
    const qs = q.toString()
    const res = await apiFetch(`${API}/api/fs/dirs${qs ? `?${qs}` : ''}`)
    const data = await res.json().catch(() => ({}))
    if (!res.ok) throw new Error(typeof data.error === 'string' ? data.error : `Could not open folder (${res.status})`)
    return data as FsDirsResponse
  },
  async createFsDir(parent: string, name: string): Promise<{ ok: boolean; path: string; name: string }> {
    const res = await apiFetch(`${API}/api/fs/mkdir`, json('POST', { parent, name }))
    const data = await res.json().catch(() => ({}))
    if (!res.ok) throw new Error(typeof data.error === 'string' ? data.error : `Could not create folder (${res.status})`)
    return data as { ok: boolean; path: string; name: string }
  },
  async createProject(name: string, role = '', rootDir = ''): Promise<Project> {
    return (await apiFetch(`${API}/api/projects`, json('POST', { name, role, root_dir: rootDir }))).json()
  },
  async patchProjectRole(id: string, role: string) {
    await apiFetch(`${API}/api/projects/${id}`, json('PATCH', { role }))
  },
  async setProjectRoot(id: string, rootDir: string) {
    await apiFetch(`${API}/api/projects/${id}`, json('PATCH', { root_dir: rootDir }))
  },
  async setProjectPreviewUrl(id: string, previewUrl: string) {
    await apiFetch(`${API}/api/projects/${id}`, json('PATCH', { preview_url: previewUrl }))
  },
  async setProjectGoal(id: string, goal: string) {
    await apiFetch(`${API}/api/projects/${id}`, json('PATCH', { goal }))
  },
  async setProjectReasoningEffort(id: string, value: string) {
    await apiFetch(`${API}/api/projects/${id}`, json('PATCH', { reasoning_effort: value }))
  },
  // Off: Glyph neither uses nor saves this project's memory facts; they are kept.
  async setProjectMemory(projectId: string, enabled: boolean): Promise<{ ok: boolean; memory_enabled: boolean }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/memory`, json('PUT', { enabled }))).json()
  },
  // Dev environment (tmux-backed): status returns the whole plan even when tmux is missing
  // (every service `state: "unknown"`, `error` naming tmux) so the tab is never just empty.
  devenvStatus: async (projectId: string): Promise<{ ok: boolean; running?: boolean; services: DevService[]; error?: string }> =>
    (await apiFetch(`${API}/api/projects/${projectId}/devenv`)).json(),
  // `already_running` + `message`: a second Start over a live session starts nothing (duplicate
  // windows, duplicate rows, a second `npm run dev` into a port conflict) and reports current state.
  devenvStart: async (projectId: string): Promise<{ ok: boolean; services?: DevService[]; error?: string; already_running?: boolean; message?: string; preview?: DevPreview }> =>
    (await apiFetch(`${API}/api/projects/${projectId}/devenv/start`, { method: 'POST' })).json(),
  // Documenting the dev environment is only honest about a run that ACTUALLY happened, so this is
  // handed the services from that start's own result — never a hand-written claim about what ran.
  devenvReadme: async (projectId: string, services: DevService[]): Promise<DevReadme> =>
    (await apiFetch(`${API}/api/projects/${projectId}/devenv/readme`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ services }),
    })).json(),
  // A partial stop (some services in `failed`) is still `ok: false` — the caller must say which
  // service would not stop, never collapse it to a generic failure toast.
  devenvStop: async (projectId: string): Promise<{ ok: boolean; stopped?: string[]; failed?: { name: string; error: string }[]; error?: string }> =>
    (await apiFetch(`${API}/api/projects/${projectId}/devenv/stop`, { method: 'POST' })).json(),
  devenvOutput: async (projectId: string, name: string): Promise<{ output: string; error?: string }> =>
    (await apiFetch(`${API}/api/projects/${projectId}/devenv/services/${name}/output`)).json(),
  // Returns whether the project was actually deleted. It can refuse (409) while an autopilot
  // shift is starting — and `apiFetch` does not throw on a non-2xx, so a caller that ignores this
  // removes the project from the list while it still exists on the server.
  async deleteProject(id: string): Promise<{ ok: boolean; error?: string }> {
    const res = await apiFetch(`${API}/api/projects/${id}`, { method: 'DELETE' })
    if (res.ok) return { ok: true }
    return { ok: false, error: (await res.json().catch(() => ({}))).error }
  },
  // Forgets what Glyph LEARNED about a project. The project, its GitHub repo link and its parts
  // (checkout paths the user typed) stay — this is not deleteProject.
  //
  // `failed` follows `devenvStop`'s rule above, and carries more weight here: a partial reset is
  // still `ok: false`, but the server clears every DB row BEFORE it touches the directory
  // (`persistence/reset.reset_project_state`), so a partial is the case where the MOST was
  // destroyed — not the least. The caller must name the entries and re-load its panels; collapsing
  // it into a generic failure toast leaves live buttons pointing at rows that are already gone.
  // The two shapes are distinguishable: a refusal-before-any-change carries no `removed`/`failed`
  // keys at all, a partial carries both.
  async resetProject(id: string): Promise<{ ok: boolean; error?: string; removed?: string[]; failed?: string[] }> {
    return (await apiFetch(`${API}/api/projects/${id}/reset`, { method: 'POST' })).json()
  },
  async getSessions(projectId: string): Promise<Session[]> {
    return (await apiFetch(`${API}/api/projects/${projectId}/sessions`)).json()
  },
  // `partId` names WHICH repository of a multi-repo solution the session works in — the server
  // resolves the working dir from it. Without this the part selection in PartsPanel was dead state:
  // clicking a part drew a ring and changed nothing a session could see.
  async createSession(projectId: string, title: string, partId?: string | null): Promise<Session> {
    return (await apiFetch(`${API}/api/projects/${projectId}/sessions`,
      json('POST', partId ? { title, part_id: partId } : { title }))).json()
  },
  async setPinned(sessionId: string, pinned: boolean) {
    await apiFetch(`${API}/api/sessions/${sessionId}`, json('PATCH', { pinned }))
  },
  async renameSession(sessionId: string, title: string) {
    await apiFetch(`${API}/api/sessions/${sessionId}`, json('PATCH', { title }))
  },
  async getOpenChats(): Promise<OpenChat[]> {
    return (await apiFetch(`${API}/api/sessions?state=open`)).json()
  },
  async getDoneChats(limit = 50, offset = 0): Promise<OpenChat[]> {
    return (await apiFetch(`${API}/api/sessions?state=done&limit=${limit}&offset=${offset}`)).json()
  },
  // A 409 ("Stop it first", "It is waiting on you") is an answer, not a failure: it resolves with
  // `ok: false` and the server's words so the caller can show them.
  async setDone(sessionId: string, done: boolean): Promise<{ ok: boolean; error?: string }> {
    const res = await apiFetch(`${API}/api/sessions/${sessionId}`, json('PATCH', { done }))
    if (res.ok) return { ok: true }
    return { ok: false, error: (await res.json().catch(() => ({}))).error }
  },
  async deleteSession(sessionId: string) {
    await apiFetch(`${API}/api/sessions/${sessionId}`, { method: 'DELETE' })
  },
  async getMessages(sessionId: string): Promise<DbMessage[]> {
    return (await apiFetch(`${API}/api/sessions/${sessionId}/messages`)).json()
  },
  // Prompts still awaiting the user (clarify/blocked/approval/password/…) — so a refresh re-shows them.
  async getPending(sessionId: string): Promise<{ pending: any[] }> {
    return (await apiFetch(`${API}/api/sessions/${sessionId}/pending`)).json()
  },
  // The session as a screen joining it now must see it: the written timeline and what the run has
  // said since (backend GET /live). Replaces getTimeline wherever a session is opened.
  async joinSession(sessionId: string, signal?: AbortSignal): Promise<JoinSnapshot> {
    const res = await apiFetch(`${API}/api/sessions/${sessionId}/live`, { signal })
    if (!res.ok) throw new Error(`live ${res.status}`)   // an older server: the caller falls back
    return res.json()
  },
  async getTimeline(sessionId: string): Promise<TimelineItem[]> {
    return (await apiFetch(`${API}/api/sessions/${sessionId}/timeline`)).json()
  },
  // Every screenshot in a session, whoever took it. The gallery used to come out of the timeline,
  // which no longer carries a sub-agent's tool rows — and on a real session all 228 were a
  // sub-agent's, so the card stopped rendering on reopen.
  async listScreenshots(sessionId: string): Promise<Array<{ id: string; summary: string | null }>> {
    return (await apiFetch(`${API}/api/sessions/${sessionId}/screenshots`)).json()
  },
  screenshotUrl(sessionId: string, toolId: string): string {
    return `${API}/api/sessions/${sessionId}/screenshots/${toolId}.png`
  },
  // Returns what the server did with it: `answered_during_run` is true when the running conversation
  // took it (a plan's coordinator, or an ordinary run's next step), false when it became the next task. Discarding that
  // made the two indistinguishable to the person who typed it.
  async enqueueTask(sessionId: string, text: string, reasoningEffort = '', deepResearch = false, depth = 'grundig', verify = true, forceSkill?: string, attachments?: string[]): Promise<{ ok: boolean; answered_during_run?: boolean }> {
    const r = await apiFetch(`${API}/api/sessions/${sessionId}/tasks`,
      json('POST', { text, reasoning_effort: reasoningEffort, deep_research: deepResearch, depth, verify, force_skill: forceSkill, attachments: attachments ?? [] }))
    // try/catch, not .catch: a response with no body (or no json method at all) throws where it is
    // called, and failing to READ the answer must never fail the send.
    try { return await r.json() } catch { return { ok: true } }
  },
  // Upload one ephemeral message attachment (doc → extracted to text, image → shown to a vision
  // model). Returns the handle; NOT indexed into project knowledge. See documents/attachments.py.
  async uploadAttachment(sessionId: string, file: File): Promise<{ ok: boolean; id?: string; kind?: string; name?: string; chars?: number; warning?: string; error?: string }> {
    const fd = new FormData()
    fd.append('file', file)
    return (await apiFetch(`${API}/api/sessions/${sessionId}/attachments`, { method: 'POST', body: fd })).json()
  },
  // Both throw on a refusal: the session record is written back only once the server has it, so a
  // switch that did not take never reads as on (store/composer.ts).
  async setAutoApprove(sessionId: string, enabled: boolean) {
    const r = await apiFetch(`${API}/api/sessions/${sessionId}/auto-approve`, json('POST', { enabled }))
    if (!r.ok) throw new Error(`auto-approve: ${r.status}`)
  },
  async setPlanMode(sessionId: string, enabled: boolean) {
    const r = await apiFetch(`${API}/api/sessions/${sessionId}/plan-mode`, json('POST', { enabled }))
    if (!r.ok) throw new Error(`plan-mode: ${r.status}`)
  },
  async getLivingPlan(sessionId: string): Promise<{ ok: boolean; plan: LivingPlan | null; markdown?: string }> {
    const res = await apiFetch(`${API}/api/sessions/${sessionId}/plan`)
    if (!res.ok) return { ok: false, plan: null }
    return res.json()
  },
  async saveLivingPlan(
    sessionId: string,
    patch: Partial<Pick<LivingPlan, 'goal' | 'out_of_scope' | 'milestones' | 'approved' | 'pause_between_milestones'>>,
  ): Promise<{ ok: boolean; plan?: LivingPlan; error?: string }> {
    const res = await apiFetch(`${API}/api/sessions/${sessionId}/plan`, json('PUT', patch))
    const body = await res.json().catch(() => ({}))
    if (res.ok && body?.ok !== false) return { ok: true, plan: body?.plan }
    return { ok: false, error: body?.error ?? body?.detail ?? `HTTP ${res.status}` }
  },
  async deleteLivingPlan(sessionId: string): Promise<{ ok: boolean }> {
    const res = await apiFetch(`${API}/api/sessions/${sessionId}/plan`, { method: 'DELETE' })
    return { ok: res.ok }
  },
  async startLivingPlan(
    sessionId: string,
    opts?: { text?: string; pause_between_milestones?: boolean },
  ): Promise<{ ok: boolean; plan?: LivingPlan; error?: string }> {
    const res = await apiFetch(`${API}/api/sessions/${sessionId}/plan/start`, json('POST', opts ?? {}))
    const body = await res.json().catch(() => ({}))
    if (res.ok && body?.ok !== false) return { ok: true, plan: body?.plan }
    return { ok: false, error: body?.error ?? body?.detail ?? `HTTP ${res.status}` }
  },
  async chatModels(): Promise<ChatModels> {
    const res = await apiFetch(`${API}/api/models/chat`)
    if (!res.ok) throw new Error(`models ${res.status}`)
    const b = await res.json()
    return {
      servers: Array.isArray(b?.servers) ? b.servers : [],
      follow: { ref: b?.follow?.ref ?? '' },
      follow_worker: { ref: b?.follow_worker?.ref ?? '' },
    }
  },
  // A refusal (unknown model, …) is an answer, not an exception: the caller shows its reason.
  async setSessionModel(sessionId: string, model: string): Promise<{ ok: boolean; error?: string }> {
    const res = await apiFetch(`${API}/api/sessions/${sessionId}`, json('PATCH', { model }))
    if (res.ok) return { ok: true }
    const body = await res.json().catch(() => ({}))
    return { ok: false, error: body?.error ?? body?.detail ?? `HTTP ${res.status}` }
  },
  async setSessionWorkerModel(sessionId: string, worker_model: string): Promise<{ ok: boolean; error?: string }> {
    const res = await apiFetch(`${API}/api/sessions/${sessionId}`, json('PATCH', { worker_model }))
    if (res.ok) return { ok: true }
    const body = await res.json().catch(() => ({}))
    return { ok: false, error: body?.error ?? body?.detail ?? `HTTP ${res.status}` }
  },
  async setSessionWorkerEffort(sessionId: string, worker_reasoning_effort: string): Promise<{ ok: boolean; error?: string }> {
    const res = await apiFetch(`${API}/api/sessions/${sessionId}`, json('PATCH', { worker_reasoning_effort }))
    if (res.ok) return { ok: true }
    const body = await res.json().catch(() => ({}))
    return { ok: false, error: body?.error ?? body?.detail ?? `HTTP ${res.status}` }
  },
  async routerStatus(serverId: string, force = false): Promise<RouterStatus> {
    const q = force ? '?force=true' : ''
    const res = await apiFetch(`${API}/api/model-servers/${encodeURIComponent(serverId)}/router${q}`)
    if (!res.ok) throw new Error(`router ${res.status}`)
    return res.json()
  },
  async routerLoad(serverId: string, model: string, nodes?: string[]): Promise<{ ok: boolean; router?: RouterStatus; error?: string }> {
    const payload = nodes && nodes.length === 1
      ? { model, node: nodes[0] }
      : nodes && nodes.length > 1
        ? { model, nodes }
        : { model }
    const res = await apiFetch(`${API}/api/model-servers/${encodeURIComponent(serverId)}/router/load`, json('POST', payload))
    const body = await res.json().catch(() => ({}))
    if (res.ok && body?.ok !== false) return { ok: true, router: body?.router }
    return { ok: false, error: body?.error ?? body?.detail ?? `HTTP ${res.status}` }
  },
  async routerUnload(serverId: string, model: string): Promise<{ ok: boolean; router?: RouterStatus; error?: string }> {
    const res = await apiFetch(`${API}/api/model-servers/${encodeURIComponent(serverId)}/router/unload`, json('POST', { model }))
    const body = await res.json().catch(() => ({}))
    if (res.ok && body?.ok !== false) return { ok: true, router: body?.router }
    return { ok: false, error: body?.error ?? body?.detail ?? `HTTP ${res.status}` }
  },
  async setServerModelParallel(
    serverId: string,
    model: string,
    parallel: number | null,
  ): Promise<{
    ok: boolean
    model_parallel?: Record<string, number>
    model_servers?: ModelServer[]
    model_servers_version?: string
    error?: string
  }> {
    const res = await apiFetch(
      `${API}/api/model-servers/${encodeURIComponent(serverId)}/model-parallel`,
      json('PATCH', { model, parallel }),
    )
    const body = await res.json().catch(() => ({}))
    if (res.ok && body?.ok !== false) {
      return {
        ok: true,
        model_parallel: body?.model_parallel,
        model_servers: body?.model_servers,
        model_servers_version: body?.model_servers_version,
      }
    }
    return { ok: false, error: body?.error ?? body?.detail ?? `HTTP ${res.status}` }
  },
  async setSessionCategory(sessionId: string, category: string) {
    await apiFetch(`${API}/api/sessions/${sessionId}`, json('PATCH', { category }))
  },
  async setSessionWorkingDir(sessionId: string, working_dir: string): Promise<string> {
    // The backend normalizes a typed/relative folder to an absolute path — return it so the UI shows
    // where the project actually lives (and the confinement gates line up).
    const res = await apiFetch(`${API}/api/sessions/${sessionId}`, json('PATCH', { working_dir }))
    const data = await res.json().catch(() => ({}))
    return typeof data.working_dir === 'string' ? data.working_dir : working_dir
  },
  async undoSession(sessionId: string): Promise<{ ok: boolean; error?: string }> {
    return (await apiFetch(`${API}/api/sessions/${sessionId}/undo`, { method: 'POST' })).json()
  },
  async getGlobalSaved(): Promise<{ tokens_in: number; tokens_out: number }> {
    return (await apiFetch(`${API}/api/global-saved`)).json()
  },
  async compressSession(sessionId: string) {
    await apiFetch(`${API}/api/sessions/${sessionId}/compress`, { method: 'POST' })
  },
  /** The person's answer to "this run left these programs running". */
  async answerLeftRunning(sessionId: string, messageId: string, action: 'stop' | 'keep'):
      Promise<{ ok: boolean; state?: LeftState; result?: LeftResult; error?: string }> {
    return (await apiFetch(`${API}/api/sessions/${sessionId}/left-running/${messageId}`,
                           json('POST', { action }))).json()
  },
  async stopSession(sessionId: string) {
    await apiFetch(`${API}/api/sessions/${sessionId}/stop`, { method: 'POST' })
  },
  async truncate(sessionId: string, messageId: string) {
    await apiFetch(`${API}/api/sessions/${sessionId}/truncate`, json('POST', { message_id: messageId }))
  },
  async branch(sessionId: string, messageId: string): Promise<{ id: string }> {
    return (await apiFetch(`${API}/api/sessions/${sessionId}/branch`, json('POST', { message_id: messageId }))).json()
  },
  async resolveApproval(id: string, approved: boolean) {
    await apiFetch(`${API}/api/approvals/${id}`, json('POST', { approved }))
  },
  async resolveEscalation(id: string, decision: 'override' | 'retry' | 'stop') {
    await apiFetch(`${API}/api/escalations/${id}`, json('POST', { decision }))
  },
  async resolveClarify(id: string, answer: string) {
    await apiFetch(`${API}/api/clarify/${id}`, json('POST', { answer }))
  },
  // Ask a running plan to stop when its CURRENT task finishes. Not the queue's pause: that gates
  // the worker between queue items and would also stop anything else you wanted to start meanwhile.
  armPauseAfterTask: async (sessionId: string) =>
    (await apiFetch(`${API}/api/sessions/${sessionId}/pause-after-task`, { method: 'POST' })).json(),
  cancelPauseAfterTask: async (sessionId: string) =>
    (await apiFetch(`${API}/api/sessions/${sessionId}/pause-after-task`, { method: 'DELETE' })).json(),
  runPlan: async (sessionId: string, override = false): Promise<{ ok: boolean; blocked?: boolean; review?: PlanReviewResult; already_queued?: boolean }> =>
    (await apiFetch(`${API}/api/sessions/${sessionId}/run-plan`, json('POST', { text: 'Execute the plan.', override }))).json(),
  planReview: async (sessionId: string): Promise<{ ok: boolean; review?: PlanReviewResult; nodes?: number }> =>
    (await apiFetch(`${API}/api/sessions/${sessionId}/plan-review`)).json(),
  decomposeTask: async (sessionId: string, nodeId: string) =>
    (await apiFetch(`${API}/api/sessions/${sessionId}/tasks/${nodeId}/decompose`, { method: 'POST' })).json(),
  // Put ONE task back in line. It becomes todo and the next run's walk reaches it in plan order —
  // unlike Run plan, which revives every blocked leaf and starts a run immediately.
  resetTask: async (sessionId: string, nodeId: string): Promise<{ ok: boolean; status?: string; error?: string }> =>
    (await apiFetch(`${API}/api/sessions/${sessionId}/tasks/${nodeId}/reset`, { method: 'POST' })).json(),
  resolveBlockedTask: async (id: string, action: string, details = ''): Promise<{ ok: boolean; error?: string; kept?: boolean }> =>
    (await apiFetch(`${API}/api/blocked-tasks/${id}`, json('POST', { action, details }))).json(),
  // A branch that did not land: keep it, try landing it again, or discard it.
  // A 409 (busy: a run is using git) still carries its JSON answer; apiFetch does not throw on it.
  resolveBranchConflict: async (id: string, action: 'keep' | 'retry' | 'discard'): Promise<{ ok: boolean; resolved?: boolean; kept?: boolean; busy?: boolean; files?: string[]; kind?: string; reason?: string; note?: string; error?: string; commands?: string[] }> =>
    (await apiFetch(`${API}/api/branch-conflicts/${id}`, json('POST', { action }))).json(),
  async resolvePassword(id: string, password: string) {
    await apiFetch(`${API}/api/passwords/${id}`, json('POST', { password }))
  },
  async listDelegations(sessionId: string): Promise<Delegation[]> {
    return (await apiFetch(`${API}/api/sessions/${sessionId}/delegations`)).json()
  },
  async delegationEvents(delegationId: string): Promise<Array<Record<string, unknown>>> {
    return (await apiFetch(`${API}/api/delegations/${delegationId}/events`)).json()
  },
  // Which behaviours spoke in one sub-agent's run — beside its thread, not in it.
  async delegationBehaviours(delegationId: string): Promise<SpokenBehaviour[]> {
    return (await apiFetch(`${API}/api/delegations/${delegationId}/behaviours`)).json()
  },
  // Every catalogued behaviour, its price, and whether `bundle` carries it. No bundle → the one
  // the server's runs are using, which the answer names.
  async behaviours(bundle?: 'small' | 'large'): Promise<BehaviourListing> {
    const r = await apiFetch(`${API}/api/behaviours${bundle ? `?bundle=${bundle}` : ''}`)
    if (!r.ok) throw new Error(`behaviours: ${r.status}`)
    return r.json()
  },
  // Every declared plugin (glyph.plugins), priced for this session: active first with what it
  // costs per turn, inactive ones with why not — the same facts a real run of this session would
  // compose from.
  async plugins(sessionId: string): Promise<{ plugins: PluginEntry[] }> {
    const r = await apiFetch(`${API}/api/plugins?session_id=${encodeURIComponent(sessionId)}`)
    if (!r.ok) throw new Error(`plugins: ${r.status}`)
    return r.json()
  },
  async getVars(projectId: string): Promise<ProjectVar[]> {
    return (await apiFetch(`${API}/api/projects/${projectId}/vars`)).json()
  },
  async setVar(projectId: string, key: string, value: string, secret: boolean) {
    await apiFetch(`${API}/api/projects/${projectId}/vars`, json('PUT', { key, value, secret }))
  },
  async deleteVar(projectId: string, key: string) {
    await apiFetch(`${API}/api/projects/${projectId}/vars/${encodeURIComponent(key)}`, {
      method: 'DELETE',
    })
  },
  async getCrons(projectId: string): Promise<Cron[]> {
    return (await apiFetch(`${API}/api/crons?project_id=${projectId}`)).json()
  },
  async createCron(projectId: string, taskText: string, intervalSeconds: number) {
    await apiFetch(`${API}/api/crons`, json('POST', {
      project_id: projectId, task_text: taskText, interval_seconds: intervalSeconds,
    }))
  },
  async setCronEnabled(id: string, enabled: boolean) {
    await apiFetch(`${API}/api/crons/${id}`, json('PATCH', { enabled }))
  },
  async deleteCron(id: string) {
    await apiFetch(`${API}/api/crons/${id}`, { method: 'DELETE' })
  },
  // A rhythm in the person's own words, parsed on the server (never guessed). Returns the server's
  // error — what the words did not say — or '' when it was created.
  async createCronInWords(projectId: string, taskText: string, words: string, work = 'task'): Promise<string> {
    const res = await apiFetch(`${API}/api/crons`, json('POST', {
      project_id: projectId, task_text: taskText, words, work,
    }))
    if (res.ok) return ''
    const body = await res.json().catch(() => ({}))
    return body.error ?? (body.missing ? `the words do not say ${body.missing}` : 'not created')
  },
  async parseCronWords(words: string): Promise<RhythmPreview> {
    return (await apiFetch(`${API}/api/crons/parse`, json('POST', { words }))).json()
  },
  async runCronNow(id: string): Promise<{ ok: boolean; session_id?: string; error?: string }> {
    return (await apiFetch(`${API}/api/crons/${id}/run`, { method: 'POST' })).json()
  },
  async getSettings(): Promise<SettingsResponse> {
    return (await apiFetch(`${API}/api/settings`)).json()
  },
  /** `{ok, warnings, model_servers_version}` — or, when the server refuses a field, FastAPI's
   *  `{detail: [{loc, msg}]}`; or `{ok: false, error}` (409) when the servers changed elsewhere.
   *  Not a patch: a field the body leaves out is reset to its default (store/settings saveSection). */
  async saveSettings(body: Partial<LlmSettings>): Promise<{ ok: boolean; warnings?: string[]; detail?: unknown; error?: string; model_servers_version?: string }> {
    return (await apiFetch(`${API}/api/settings`, json('PUT', body))).json()
  },
  /** Theme and motion only, saved the moment they are picked — no model check, no model refresh,
   *  none of the Connection section's Save. Rejects only on a network failure. */
  async saveAppearance(body: { ui_theme?: string; ui_motion?: 'full' | 'reduced' | 'off' }): Promise<{ ok: boolean; error?: string }> {
    const r = await apiFetch(`${API}/api/settings/appearance`, json('PUT', body))
    if (!r.ok) { const b = await r.json().catch(() => ({})); return { ok: false, error: b.error ?? `HTTP ${r.status}` } }
    return { ok: true }
  },
  async fetchModels(baseUrl: string, apiKey = ''): Promise<{ ok: boolean; models?: string[]; error?: string }> {
    // POST, so the provider key never sits in a URL (and so never in the server's access log)
    return (await apiFetch(`${API}/api/models`, json('POST', { base_url: baseUrl, api_key: apiKey }))).json()
  },
  /** One configured (saved) model server's models, for the role pickers. `ok: false` with the reason
   *  for a server that is down; bounded at 10 s server-side. */
  async serverModels(serverId: string): Promise<{ ok: boolean; models?: string[]; context?: Record<string, number>; error?: string }> {
    const r = await apiFetch(`${API}/api/model-servers/${encodeURIComponent(serverId)}/models`)
    return r.json()
  },
  async detectProviders(): Promise<{ providers: Provider[] }> {
    return (await apiFetch(`${API}/api/detect-providers`)).json()
  },
  async modelStatus(): Promise<ModelStatus> {
    return (await apiFetch(`${API}/api/model-status`)).json()
  },
  async getTools(projectId: string): Promise<ToolInfo[]> {
    return (await apiFetch(`${API}/api/tools?project_id=${projectId}`)).json()
  },
  async toggleTool(projectId: string, name: string, enabled: boolean) {
    await apiFetch(`${API}/api/tools`, json('PATCH', { project_id: projectId, name, enabled }))
  },
  async toggleSkill(projectId: string, name: string, enabled: boolean) {
    await apiFetch(`${API}/api/skills`, json('PATCH', { project_id: projectId, name, enabled }))
  },
  async getArchivedSkills(projectId: string) {
    return (await apiFetch(`${API}/api/skills/archived?project_id=${projectId}`)).json()
  },
  async restoreSkill(projectId: string, name: string, tier: string) {
    await apiFetch(`${API}/api/skills/restore`, json('POST', { project_id: projectId, name, tier }))
  },
  getNotifications: async (): Promise<{ items: AppNotification[]; unread: number }> =>
    (await apiFetch(`${API}/api/notifications`)).json(),
  readNotification: async (id: string) => apiFetch(`${API}/api/notifications/${id}/read`, { method: 'POST' }),
  readAllNotifications: async () => apiFetch(`${API}/api/notifications/read-all`, { method: 'POST' }),
  deleteNotification: async (id: string) => apiFetch(`${API}/api/notifications/${id}`, { method: 'DELETE' }),
  getOverview: async () => (await apiFetch(`${API}/api/overview`)).json(),
  getBlueprint: async (sessionId: string): Promise<{ nodes: BlueprintNode[]; plan?: PlanRecord }> =>
    (await apiFetch(`${API}/api/sessions/${sessionId}/blueprint`)).json(),
  async getComponents(projectId: string): Promise<ComponentsResponse> {
    return (await apiFetch(`${API}/api/projects/${projectId}/components`)).json()
  },
  async addComponent(projectId: string, body: Partial<Component>): Promise<ComponentsResponse> {
    return (await apiFetch(`${API}/api/projects/${projectId}/components`, json('POST', body))).json()
  },
  async patchComponent(projectId: string, id: string, body: Partial<Component>): Promise<ComponentsResponse> {
    return (await apiFetch(`${API}/api/projects/${projectId}/components/${id}`, json('PATCH', body))).json()
  },
  async deleteComponent(projectId: string, id: string): Promise<ComponentsResponse> {
    return (await apiFetch(`${API}/api/projects/${projectId}/components/${id}`, { method: 'DELETE' })).json()
  },
  async getComponentContract(projectId: string, id: string): Promise<{ ok: boolean; contract?: Contract; error?: string }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/components/${id}/contract`)).json()
  },
  async auditComponents(projectId: string): Promise<{ ok: boolean; proposals: Proposal[]; error?: string }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/components/audit`)).json()
  },
  async getProposals(projectId: string): Promise<{ proposals: Proposal[]; config: ImproveConfig; github?: boolean; autopilot?: Autopilot; autopilot_log?: AutopilotLogLine[] }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/improve/proposals`)).json()
  },
  async autopilot(projectId: string, action: 'play' | 'pause'): Promise<{
    ok: boolean; state?: string; error?: string; uncommitted?: Uncommitted | null
  }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/improve/autopilot`, json('POST', { action }))).json()
  },
  // --- source control: the bar that is only there when there is something waiting ------------
  // Its own endpoints, not a reuse of `commitUncommitted` above: that one commits AND STARTS THE
  // AUTOPILOT, which is the weld this feature exists to cut. Pressing Commit here commits.
  async sourceControl(projectId: string): Promise<{ ok: boolean; repos: SourceControlRepo[] }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/source-control`)).json()
  },
  // `root` and `paths` travel from the row the person actually read: the bar is on every screen and
  // survives a project switch, and a tree re-read at press time is not the tree they approved.
  async sourceControlCommit(projectId: string, repo: SourceControlRepo, message: string,
                            paths?: string[]): Promise<{
    ok: boolean; sha?: string; branch?: string; committed?: string[]; error?: string
  }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/source-control/commit`,
      json('POST', { root: repo.root, message, paths: paths ?? repo.files.map((f) => f.path) }))).json()
  },
  /** One uncommitted file's change, for the Changes tab. */
  async sourceControlDiff(projectId: string, root: string, path: string, whole = false): Promise<{
    ok: boolean; path?: string; code?: string; diff?: string; binary?: boolean; truncated?: boolean
    error?: string
  }> {
    const q = new URLSearchParams({ root, path, ...(whole ? { whole: 'true' } : {}) })
    return (await apiFetch(`${API}/api/projects/${projectId}/source-control/diff?${q}`)).json()
  },
  /** A commit message the model writes from the picked files' changes. */
  async sourceControlSuggest(projectId: string, root: string, paths: string[]): Promise<{
    ok: boolean; message?: string; error?: string
  }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/source-control/suggest`,
      json('POST', { root, paths }))).json()
  },
  // Merge the checked-out branch into the default branch (glyph/improve/deliver.py:merge_offer).
  // `branch`/`sha` are what the row was drawn from: the server refuses if either has moved since.
  async sourceControlMerge(projectId: string, root: string, branch: string, sha: string): Promise<{
    ok: boolean; route?: 'github' | 'local'; pr_url?: string; number?: number; note?: string
    error?: string
  }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/source-control/merge`,
      json('POST', { root, branch, sha }))).json()
  },
  async sourceControlPush(projectId: string, repo: SourceControlRepo): Promise<{
    ok: boolean; pushed?: number; upstream?: string; branch?: string; error?: string
  }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/source-control/push`,
      json('POST', { root: repo.root }))).json()
  },
  // The first push of a branch that has never had one — `git push -u <remote> <branch>`. Its own
  // call rather than a flag on Push, because the two refuse in opposite directions: the server's
  // push refuses WITHOUT an upstream (so `push.autoSetupRemote` cannot invent a remote branch behind
  // a one-word button) and publish refuses WITH one.
  async sourceControlPublish(projectId: string, repo: SourceControlRepo): Promise<{
    ok: boolean; branch?: string; upstream?: string; remote?: string; published?: number
    error?: string
  }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/source-control/publish`,
      json('POST', { root: repo.root }))).json()
  },
  // Stash, not discard: in Glyph the AGENT may have made these changes while nobody was watching,
  // so throwing them away throws away work no one has read. `recover` is the command that brings
  // it back, and the bar shows it — "recoverable" nobody is told how to act on is not recoverable.
  async sourceControlSetAside(projectId: string, repo: SourceControlRepo): Promise<{
    ok: boolean; ref?: string; recover?: string; stash_message?: string; error?: string
  }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/source-control/set-aside`,
      json('POST', { root: repo.root }))).json()
  },
  // Discard from the Changes tab, where the change is on screen: the files go clean, and the work
  // is kept in a marked stash the bar lists with Put back — a wrong press costs nothing.
  async sourceControlDiscard(projectId: string, root: string, paths: string[]): Promise<{
    ok: boolean; discarded?: string[]; ref?: string; token?: string; recover?: string; error?: string
  }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/source-control/discard`,
      json('POST', { root, paths }))).json()
  },
  // By TOKEN, never by `stash@{N}`: refs are positions, and one `git stash` between the bar's last
  // poll and this press renumbers every one of them. The server refuses any entry that is not the
  // person's own — a fix run's bracket belongs to that run.
  async sourceControlPutBack(projectId: string, repo: SourceControlRepo, token: string): Promise<{
    ok: boolean; restored?: boolean; ref?: string; error?: string
  }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/source-control/put-back`,
      json('POST', { root: repo.root, token }))).json()
  },
  // The branch autopilot WORKS ON — a release line like `beta`. Fixes are cut from it and their PRs
  // target it, so a shift accumulates somewhere you test before merging to production. '' = each
  // repository's own default branch. `create: true` is the user's explicit click to make the branch
  // where it is missing; without it a missing branch is reported, never invented.
  async getAutopilotWorkBranch(projectId: string): Promise<{
    ok: boolean; branch: string; parts: WorkBranchPart[]
  }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/improve/autopilot/work-branch`)).json()
  },
  async setAutopilotWorkBranch(projectId: string, branch: string, create = false): Promise<{
    ok: boolean; branch: string; created: string[]; problems?: string[]; parts: WorkBranchPart[]
  }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/improve/autopilot/work-branch`,
      json('POST', { branch, create }))).json()
  },
  // Bring the working line home: one PR per repository, line -> default branch. Never a merge —
  // this is the moment the work reaches production, and that is the human's to approve.
  // `parts` names the repositories to release; omitted = every one with work on the line.
  async releaseWorkBranch(projectId: string, parts?: string[]): Promise<{
    ok: boolean; opened: { part: string; url: string; ahead: number }[]
    problems: string[]; skipped: string[]; note?: string; error?: string
  }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/improve/autopilot/work-branch/release`,
      json('POST', parts ? { parts } : {}))).json()
  },
  draftScope: async (sessionId: string, description: string): Promise<{ ok: boolean; drafted?: string[]; dimensions?: ScopeDimension[]; error?: string }> =>
    (await apiFetch(`${API}/api/sessions/${sessionId}/scope/draft`, json('POST', { description }))).json(),
  patchScope: async (sessionId: string, dimension: string, value: string, skipped = false): Promise<{ ok: boolean; dimensions?: ScopeDimension[]; error?: string }> =>
    (await apiFetch(`${API}/api/sessions/${sessionId}/scope/${dimension}`, json('PATCH', { value, skipped }))).json(),
  getScope: async (sessionId: string): Promise<{ dimensions: ScopeDimension[]; ledger?: ScopeLedger; spec?: ProjectSpecData | null }> =>
    (await apiFetch(`${API}/api/sessions/${sessionId}/scope`)).json(),
  getProcesses: async (): Promise<{ running: ProcRecord[]; history: ProcRecord[] }> =>
    (await apiFetch(`${API}/api/processes`)).json(),
  stopProcess: async (id: string): Promise<{ ok: boolean }> =>
    (await apiFetch(`${API}/api/processes/${id}/stop`, { method: 'POST' })).json(),
  getProcessLog: async (id: string): Promise<{ log: string; missing: boolean }> =>
    (await apiFetch(`${API}/api/processes/${id}/log`)).json(),
  deleteProcess: async (id: string) =>
    (await apiFetch(`${API}/api/processes/${id}`, { method: 'DELETE' })).json(),
  /** `commit` is what is on disk; `loaded` what this server started on; `stale` — the backend on
   *  disk is not the backend running, so a restart is owed. `ui_stale` — the served interface
   *  (frontend/dist, built from `ui_built`) is older than the frontend on disk, so a rebuild is. */
  version: async (): Promise<{
    commit: string; dirty: boolean; loaded?: string; stale?: boolean
    ui_built?: string | null; ui_stale?: boolean; ui_rebuilding?: boolean
  }> => (await apiFetch(`${API}/api/version`)).json(),
  /** Rebuild frontend/dist in the background — local only, one at a time. */
  rebuildUi: async (): Promise<UiBuild & { ok: boolean }> =>
    (await apiFetch(`${API}/api/ui/rebuild`, { method: 'POST' })).json(),
  uiBuild: async (): Promise<UiBuild> => (await apiFetch(`${API}/api/ui/rebuild`)).json(),
  /** Gracefully stop the local Glyph server — loopback only. */
  shutdown: async (): Promise<{ ok: boolean; error?: string }> =>
    (await apiFetch(`${API}/api/shutdown`, { method: 'POST' })).json(),

  async getParts(projectId: string): Promise<{ parts: Part[] }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/parts`)).json()
  },
  async addPart(projectId: string, body: Partial<Part>): Promise<{ ok: boolean; error?: string; part?: Part }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/parts`, json('POST', body))).json()
  },
  async patchPart(projectId: string, partId: string, body: Partial<Omit<Part, 'is_default'>> & { is_default?: boolean }): Promise<{ ok: boolean; parts: Part[] }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/parts/${partId}`, json('PATCH', body as any))).json()
  },
  async deletePart(projectId: string, partId: string): Promise<{ ok: boolean; parts: Part[] }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/parts/${partId}`, { method: 'DELETE' })).json()
  },
  async linkRepos(projectId: string): Promise<LinkReposResult> {
    return (await apiFetch(`${API}/api/projects/${projectId}/parts/link-repos`, { method: 'POST' })).json()
  },
  async scanParts(projectId: string): Promise<PartScanResult> {
    return (await apiFetch(`${API}/api/projects/${projectId}/parts/scan`, { method: 'POST' })).json()
  },
  async getOrientation(projectId: string, partId: string): Promise<OrientationResponse> {
    return (await apiFetch(`${API}/api/projects/${projectId}/parts/${partId}/orientation`)).json()
  },
  async putOrientation(projectId: string, partId: string, body: Partial<Orientation>): Promise<OrientationResponse> {
    return (await apiFetch(`${API}/api/projects/${projectId}/parts/${partId}/orientation`, json('PUT', body))).json()
  },
  // Removes ONE part's orientation, leaving the part and its folder alone — the targeted undo for a
  // claim that should not have been recorded at all.
  async deleteOrientation(projectId: string, partId: string): Promise<OrientationResponse> {
    return (await apiFetch(`${API}/api/projects/${projectId}/parts/${partId}/orientation`, { method: 'DELETE' })).json()
  },


  // MCP servers (model-context-protocol client) — manage external tool servers.
  getMcpServers: async (): Promise<McpServer[]> =>
    (await apiFetch(`${API}/api/mcp/servers`)).json(),
  addMcpServer: async (cfg: McpServerConfig): Promise<{ ok: boolean }> =>
    (await apiFetch(`${API}/api/mcp/servers`, json('POST', cfg))).json(),
  updateMcpServer: async (name: string, cfg: McpServerConfig): Promise<{ ok: boolean }> =>
    (await apiFetch(`${API}/api/mcp/servers/${encodeURIComponent(name)}`, json('PUT', cfg))).json(),
  deleteMcpServer: async (name: string): Promise<{ ok: boolean }> =>
    (await apiFetch(`${API}/api/mcp/servers/${encodeURIComponent(name)}`, { method: 'DELETE' })).json(),
  importMcp: async (obj: unknown): Promise<{ ok: boolean; imported: string[] }> =>
    (await apiFetch(`${API}/api/mcp/import`, json('POST', obj))).json(),
  reconnectMcpServer: async (name: string): Promise<{ ok: boolean }> =>
    (await apiFetch(`${API}/api/mcp/servers/${encodeURIComponent(name)}/reconnect`, { method: 'POST' })).json(),
  getMcpServerTools: async (name: string): Promise<McpTool[]> =>
    (await apiFetch(`${API}/api/mcp/servers/${encodeURIComponent(name)}/tools`)).json(),
  connectMcpOAuth: async (name: string): Promise<{ ok: boolean; auth_url?: string; error?: string }> =>
    (await apiFetch(`${API}/api/mcp/servers/${encodeURIComponent(name)}/connect`, { method: 'POST' })).json(),

  // GitHub repos — clone/manage repos Glyph can work in and push to via a bot token.
  async getGithubRepos(): Promise<GithubRepo[]> {
    const r = await apiFetch(`${API}/api/github/repos`); return r.json()
  },
  async addGithubRepo(url: string, default_branch: string | null, autonomy_level: string) {
    const res = await apiFetch(`${API}/api/github/repos`, json('POST', { url, default_branch, autonomy_level }))
    if (!res.ok) {
      const body = await res.json().catch(() => ({}))
      throw new Error(body.error ?? `HTTP ${res.status}`)
    }
  },
  async removeGithubRepo(slug: string, purge = false) {
    await apiFetch(`${API}/api/github/repos/${slug}?purge=${purge}`, json('DELETE', {}))
  },
  async setDesk(slug: string, body: DeskSetting): Promise<{ ok: boolean; error?: string }> {
    return (await apiFetch(`${API}/api/github/repos/${slug}/desk`, json('PUT', body))).json()
  },
  async getBranches(slug: string): Promise<{ ok: boolean; branches?: string[]; suggested?: string; error?: string }> {
    return (await apiFetch(`${API}/api/github/repos/${slug}/branches`)).json()
  },
  // The person's explicit click: a new branch on GitHub, from the repository's default branch.
  async createBranch(slug: string, name: string): Promise<{
    ok: boolean; branch?: string; from?: string; created?: boolean; error?: string
  }> {
    return (await apiFetch(`${API}/api/github/repos/${slug}/branches`, json('POST', { name }))).json()
  },
  async setProjectWorker(projectId: string, ref: string) {
    await apiFetch(`${API}/api/projects/${projectId}`, json('PATCH', { desk_worker_model: ref }))
  },
  async getDeployCandidates(projectId: string): Promise<{ ok: boolean; candidates?: DeployCandidate[] }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/deploy/candidates`)).json()
  },
  async getDeploys(projectId: string): Promise<{ ok: boolean; deploys?: DeskDeployRow[] }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/deploys`)).json()
  },
  async confirmDeploy(projectId: string, body: DeployConfirm): Promise<{ ok: boolean; deploy?: DeskDeployRow; error?: string }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/deploys`, json('PUT', body))).json()
  },
  async removeDeploy(projectId: string, deployId: string) {
    await apiFetch(`${API}/api/projects/${projectId}/deploys/${deployId}`, json('DELETE', {}))
  },
  async getBetaAccounts(projectId: string): Promise<{ ok: boolean; user?: 'ok' | 'missing'; admin?: 'ok' | 'missing' }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/beta-accounts`)).json()
  },
  async makeBetaAccounts(projectId: string, deployId: string): Promise<{ ok: boolean; session_id?: string; error?: string }> {
    return (await apiFetch(`${API}/api/projects/${projectId}/beta-accounts`, json('POST', { deploy_id: deployId }))).json()
  },
  async getDesk(projectId: string): Promise<DeskView> {
    return (await apiFetch(`${API}/api/projects/${projectId}/desk`)).json()
  },
  async getDeskHistory(projectId: string, limit: number): Promise<DeskHistoryView> {
    return (await apiFetch(`${API}/api/projects/${projectId}/desk/history?limit=${limit}`)).json()
  },
  async getHunts(slug: string): Promise<{ ok: boolean; hunts?: DeskHunt[]; status?: DeskHuntStatus | null }> {
    return (await apiFetch(`${API}/api/github/repos/${slug}/hunts`)).json()
  },
  async triggerHunt(slug: string): Promise<{ ok: boolean; queued?: boolean; busy?: boolean; status?: DeskHuntStatus | null; error?: string }> {
    return (await apiFetch(`${API}/api/github/repos/${slug}/hunts/now`, { method: 'POST' })).json()
  },
  async retrySetup(slug: string): Promise<{ ok: boolean; error?: string }> {
    return (await apiFetch(`${API}/api/github/repos/${slug}/setup/retry`, { method: 'POST' })).json()
  },
  async setDeskContainers(projectId: string, allowed: boolean) {
    await apiFetch(`${API}/api/projects/${projectId}`, json('PATCH', { desk_start_containers: allowed }))
  },
  async setProjectTester(projectId: string, ref: string) {
    await apiFetch(`${API}/api/projects/${projectId}`, json('PATCH', { desk_tester_model: ref }))
  },
  async setGithubRepoAutonomy(slug: string, level: string) {
    await apiFetch(`${API}/api/github/repos/${slug}/autonomy`, json('PUT', { level }))
  },
  async getRepoIssues(slug: string): Promise<{ ok: boolean; issues?: GithubIssue[]; error?: string }> {
    const r = await apiFetch(`${API}/api/github/repos/${slug}/issues`); return r.json()
  },
  async repoIssueAction(slug: string, number: number, action: string): Promise<{ ok: boolean; session_id?: string; project_id?: string }> {
    const r = await apiFetch(`${API}/api/github/repos/${slug}/issues/${number}/${action}`, json('POST', {}))
    return r.json()
  },
  async getRepoPulls(slug: string): Promise<{ ok: boolean; pulls?: GithubPull[]; error?: string }> {
    const r = await apiFetch(`${API}/api/github/repos/${slug}/pulls`); return r.json()
  },
  async repoPrAction(slug: string, number: number, action: string): Promise<{ ok: boolean; session_id?: string; project_id?: string }> {
    const r = await apiFetch(`${API}/api/github/repos/${slug}/pulls/${number}/${action}`, json('POST', {}))
    return r.json()
  },
  async repoReview(slug: string): Promise<{ ok: boolean; session_id?: string; project_id?: string }> {
    const r = await apiFetch(`${API}/api/github/repos/${slug}/review`, json('POST', {})); return r.json()
  },
  async syncGithubRepo(slug: string): Promise<{ ok: boolean; branch?: string; pushed?: boolean; push_error?: string; error?: string }> {
    return (await apiFetch(`${API}/api/github/repos/${slug}/sync`, json('POST', {}))).json()
  },
  async githubStatus(): Promise<GithubStatus> {
    const r = await apiFetch(`${API}/api/github/status`); return r.json()
  },
  // GitHub's app manifest flow: the app to post, and the GitHub page to post it to.
  async githubAppManifest(owner: string, origin: string): Promise<{ ok: boolean; action?: string; manifest?: Record<string, unknown>; error?: string }> {
    const r = await apiFetch(`${API}/api/github/app/manifest`, json('POST', { owner, origin }))
    return r.json()
  },
  async githubAppManual(owner: string, appId: number, pem: string): Promise<{ ok: boolean; owner?: string; bot_login?: string; error?: string }> {
    const r = await apiFetch(`${API}/api/github/app/manual`, json('POST', { owner, app_id: appId, pem }))
    return r.json()
  },
  async githubAppDisconnect(owner: string): Promise<{ ok: boolean; manage_url?: string; error?: string }> {
    const r = await apiFetch(`${API}/api/github/app/${encodeURIComponent(owner)}`, { method: 'DELETE' })
    return r.json()
  },
  async setGithubToken(token: string): Promise<{ ok: boolean; bot_login: string | null }> {
    const r = await apiFetch(`${API}/api/github/token`, json('PUT', { token }))
    return r.json()
  },

  authStatus: async (): Promise<{ network_access: boolean; has_credentials: boolean; authed: boolean }> =>
    (await apiFetch(`${API}/api/auth/status`)).json(),
  logoutApi: async (): Promise<void> => {
    await apiFetch(`${API}/api/logout`, { method: 'POST' })
  },
  setCredentials: async (username: string, password: string): Promise<{ ok: boolean; error?: string }> => {
    const res = await apiFetch(`${API}/api/auth/credentials`, json('PUT', { username, password }))
    if (!res.ok) {
      const body = await res.json().catch(() => ({}))
      return { ok: false, error: body.error ?? `HTTP ${res.status}` }
    }
    return { ok: true }
  },
  setNetwork: async (enabled: boolean): Promise<{ ok: boolean; error?: string }> => {
    const res = await apiFetch(`${API}/api/auth/network`, json('PUT', { enabled }))
    if (!res.ok) {
      const body = await res.json().catch(() => ({}))
      return { ok: false, error: body.error ?? `HTTP ${res.status}` }
    }
    return { ok: true }
  },
  // ---- phone app + push ----
  // keepalive: a phone that locks cancels a plain fetch, and the hidden report is the one that must land.
  postPresence: async (sid: string, visible: boolean, opts?: { keepalive?: boolean }): Promise<void> => {
    await apiFetch(`${API}/api/presence`, { ...json('POST', { session_id: sid, visible }), keepalive: opts?.keepalive })
  },
  pushPublicKey: async (): Promise<{ key: string }> =>
    (await apiFetch(`${API}/api/push/public-key`)).json(),
  pushSubscribe: async (body: PushSubscribeBody): Promise<{ id: string }> => {
    const res = await apiFetch(`${API}/api/push/subscribe`, json('POST', body))
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error ?? `HTTP ${res.status}`)
    return res.json()
  },
  pushList: async (): Promise<PushDevice[]> => (await apiFetch(`${API}/api/push/subscriptions`)).json(),
  pushUpdate: async (id: string, patch: { device?: string; prefs?: Record<string, unknown> }): Promise<void> => {
    await apiFetch(`${API}/api/push/subscriptions/${encodeURIComponent(id)}`, json('PATCH', patch))
  },
  pushDelete: async (id: string): Promise<void> => {
    await apiFetch(`${API}/api/push/subscriptions/${encodeURIComponent(id)}`, { method: 'DELETE' })
  },
  pushTest: async (id: string): Promise<{ ok: boolean; result?: string }> =>
    (await apiFetch(`${API}/api/push/subscriptions/${encodeURIComponent(id)}/test`, { method: 'POST' })).json(),
  phoneStatus: async (): Promise<PhoneStatus> => (await apiFetch(`${API}/api/phone`)).json(),
  // 409 carries {problem} (no_credentials / port_busy) in the same shape, so a refusal is data, not a throw.
  phoneEnable: async (): Promise<PhoneStatus & { problem?: string }> =>
    (await apiFetch(`${API}/api/phone/enable`, { method: 'POST' })).json(),
  phoneDisable: async (): Promise<PhoneStatus> =>
    (await apiFetch(`${API}/api/phone/disable`, { method: 'POST' })).json(),
  phoneQrUrl: (): string => `${API}/api/phone/qr.svg`,
}

export type PushSubscribeBody = {
  endpoint: string
  keys: { p256dh: string; auth: string }
  // Omitted by the Settings button: the server names the device from the request's user agent.
  device?: string
  origin_url: string
}
export type PushDevice = { id: string; device: string; origin_url: string; prefs?: unknown; [k: string]: unknown }
export type PhoneStatus = {
  enabled: boolean
  listener: boolean
  has_credentials: boolean
  state: { ok: boolean; url: string | null; ours: boolean; problem: string | null; detail: string | null; taken_by: string | null }
}

/** One behaviour that spoke, summed over a run (backend agent/behaviours.py). */
export type SpokenBehaviour = { name: string; count: number; tokens: number }

/** One catalogued behaviour as GET /api/behaviours lists it. `cost` is what it adds when it speaks;
 *  for a `dynamic` one only its fixed part — a floor. `active`: the asked-for bundle carries it. */
export type BehaviourEntry = { name: string; purpose: string; hook: string; bundles: string[]
  avoid_when: string; required: boolean; dynamic: boolean; cost: number; active: boolean }

/** GET /api/behaviours: the bundle the rows were listed for, and the rows. */
export type BehaviourListing = { bundle: string; rows: BehaviourEntry[] }

/** One declared plugin (backend glyph/plugins) as GET /api/plugins lists it for a session. `price`
 *  is tokens per turn while active (0 when inactive — law 8: off means absent); `price_when_fetched`
 *  is the schema cost of its `on_request_tools`, so an on-request plugin (github/images/browser)
 *  does not read as free. `reason` explains an inactive plugin in plain words from its own evidence. */
export type PluginEntry = { name: string; purpose: string; avoid_when: string; active: boolean
  reason: string; tools: string[]; on_request_tools: string[]; price: number
  price_when_fetched: number }

export type Delegation = { id: string; session_id: string; employee_id: string | null
  parent_delegation_id: string | null
  task: string          // the whole prompt it was handed, thousands of characters
  title?: string        // what to call it; '' on rows that predate the column
  status: string        // done | error | stopped | running
  branch?: string       // the branch it worked on in a concurrent turn; '' when it worked in the checkout
  result: string }

export type Category = { name: string; model: string }
/** One OpenAI-compatible server Glyph calls models on. The first is the primary; its address and key
 *  are the top-level `base_url`/`api_key`. `api_key` comes back as the mask (lib/modelServers KEY_MASK)
 *  when one is stored — send it back unchanged to keep it, "" to remove it. `parallel` is how many
 *  requests it takes at once (1–16). */
export type ModelServer = {
  id: string
  name: string
  base_url: string
  api_key: string
  api_key_set?: boolean
  parallel: number
  /** Optional per-model slot overrides (`model_id -> 1..16`), e.g. 4 for a 120 GB orchestrator
   *  and 8 for a 35B worker on a multi-node Slipstream router. */
  model_parallel?: Record<string, number>
  /** The screen's own key for a row, never sent: a new server's id follows its name as it is
   *  typed, and a React key that followed it would remount the input on every keystroke. */
  ui_key?: string
}
export type LlmSettings = {
  base_url: string
  model: string
  /** The mask when a key is stored (never the key itself); sending the mask back keeps it. */
  api_key: string
  api_key_set?: boolean
  /** Role/model fields may name `"<server id>::<model id>"` for a model on a server other than the
   *  primary; the primary's models stay unqualified. */
  model_servers?: ModelServer[]
  /** Which server list GET showed (backend `servers_version`). Sent back on save: a list that
   *  changed since (the CLI's /servers, another tab) is never overwritten — the save is refused. */
  model_servers_version?: string
  utility_model: string
  execution_model: string
  worker_reasoning_effort?: string
  role_reasoning_effort?: Record<string, string>
  decomposition_model?: string
  verification_model?: string
  escalation_model?: string
  categories: Category[]
  approve_risky: boolean
  browser_vision: boolean
  godot_backend: string
  godot_editor_autorestart?: boolean
  searxng_url: string
  // Web search: which provider is asked first (the others are fallbacks). Brave's key comes back
  // masked; saving the mask keeps it, an empty field clears it.
  search_provider?: 'browser' | 'searxng' | 'brave'
  search_browser_url?: string
  brave_api_key?: string
  brave_api_key_set?: boolean
  // Image generation (spec §9). An empty URL means Glyph runs Qwen-Image 2.1 on this machine.
  image_gen_enabled?: boolean
  video_gen_enabled?: boolean
  workspace?: string
  model_routing: boolean
  single_model?: boolean
  self_improve: boolean
  // Appearance (redesign spec §1/§2). The theme id names a file in frontend/src/themes; missing or
  // unknown falls back to the default there (getTheme/applyTheme). Motion is how much the UI moves:
  // missing reads as "full"; the OS asking for reduced motion lowers "full" to "reduced"
  // (frontend/src/motion/useMotion.ts).
  ui_theme?: string
  ui_motion?: 'full' | 'reduced' | 'off'
  verify_before_done?: boolean
  skill_archive_days?: number
  max_steps?: number
  /** The main model's window: learned from a rejection (0 = none), and what its server reports now
   *  (0 = unknown). Shown, never set — the server decides its window. */
  learned_context?: number
  loaded_context?: number
  /** What each think level measured on the configured model; {} until it is measured. */
  effort_levels?: Record<string, string>
  effort_options?: string[]
  auto_decompose?: boolean
  stop_containers_on_quit?: boolean
  loop_nudge?: number
  loop_stop?: number
}
export type Preset = { id: string; name: string; base_url: string }
export type SettingsResponse = LlmSettings & { presets: Preset[] }
export type ProjectVar = { key: string; value: string; secret: boolean }
export type SearchHit = { session_id: string; project_id: string; title: string; snippet: string }
// One row per queued or running ITEM: a session can be queued more than once (a chat, then its
// plan). `status` is the item's own, `label` says what kind of run it is, `item_id` addresses it.
export type QueueItem = { session_id: string; title: string; status: string; project_id: string; project: string;
  item_id?: number; label?: string }

// One in-flight (or queued) model call, as pushed on the `llm_queue` ws event / GET /api/llm-queue.
export type LlmCall = { id: string; model: string; state: 'queued' | 'running' | 'waiting_media'; kind?: 'image' | 'video'; since: number; elapsed_ms: number; server?: string; session?: string }
// How fast a server's model WRITES, from its last few measured calls (agent/llm.py `llm_speed`):
// tokens per second after the first token (reading the prompt does not count), the mean time to
// that first token, the latest call's model and when it was measured (`at`, epoch seconds). Keyed by
// server id on the `llm_queue` push and GET /api/llm-queue; a server with no measured call is absent.
export type ModelSpeed = {
  tok_s: number | null; ttft_ms: number | null; model: string | null; samples: number; at: number | null
  streams?: number | null
  total_tok_s?: number | null
  live?: boolean
}
export type ServerSpeed = {
  /** PER STREAM, at the latest load: the mean writing speed of the last few calls made with
   *  `streams` calls running on the server at once. */
  tok_s: number | null; ttft_ms: number | null; model: string | null; samples: number; at: number | null
  streams?: number | null
  /** The server's own: combined tokens/sec across all streams (live while streaming, else last minute). */
  total_tok_s?: number | null
  /** True while streams are actively writing on this server right now (live combined rate). */
  live?: boolean
  /** Optional per-model speed breakdown (keeps coexisting Slipstream models separate). */
  models?: Record<string, ModelSpeed>
}


export type Cron = {
  id: string
  project_id: string
  task_text: string
  interval_seconds: number
  enabled: number
  next_run: number | null
  // A rhythm the person said in words (empty on an interval cron): the words themselves, how the
  // server read them, and its next run in the server's own time zone.
  words?: string
  work?: string
  source?: string
  describe?: string
  next_run_local?: string
}

/** How the server reads the words for a schedule — or what they leave out. */
export type RhythmPreview =
  | { ok: true; describe: string; kind: string; assumed: string[]; tz: string; next_runs: string[] }
  | { ok: false; missing: string; words: string }

export type AppNotification = {
  id: string
  project_id: string | null
  kind: string
  title: string
  body: string
  session_id: string | null
  area_id: string | null
  source?: string | null
  read: number
  created_at: string
}

export type ProcRecord = {
  id: string; project_id: string | null; session_id: string | null; command: string;
  cwd: string | null; pid: number | null; status: string; exit_code: number | null;
  log_path: string | null; started_at: string; ended_at: string | null; kind: string;
  rss_bytes?: number | null; cpu_percent?: number | null
}

export type McpTransport = 'stdio' | 'http' | 'sse'
export type McpServerState = 'connected' | 'error' | 'disabled'
// A configured MCP server as returned by GET /api/mcp/servers (config + live status).
export type McpServer = {
  name: string
  transport: McpTransport
  command?: string | null
  args?: string[]
  env?: Record<string, string>
  url?: string | null
  auth?: { type?: string; token_ref?: string; scope?: string } | null
  trusted: boolean
  pinned?: string[]
  enabled: boolean
  state: McpServerState
  tools: number
  error: string | null
  // Derived by Glyph itself from a Godot project's own files on every startup (Fennara MCP
  // servers) rather than stored in the user's saved list — deleting one would only make it
  // reappear, so the UI shows it as provisioned instead of offering Delete.
  provisioned?: boolean
  project_id?: string
  cwd?: string
  connect_timeout?: number | null
  call_timeout?: number | null
  // A bearer server with a token on file. The token itself is never returned.
  has_token?: boolean
}
// The write shape (no live status fields) accepted by POST/PUT.
export type McpServerConfig = {
  name: string
  transport: McpTransport
  command?: string | null
  args?: string[]
  env?: Record<string, string>
  url?: string | null
  auth?: { type?: string; token_ref?: string; scope?: string } | null
  trusted: boolean
  pinned?: string[]
  enabled: boolean
  project_id?: string
  cwd?: string
  connect_timeout?: number | null
  call_timeout?: number | null
  // Write-only: stored in the secret store under auth.token_ref. Omit to keep the stored token.
  bearer_token?: string
}
export type McpTool ={ server: string; name: string; description: string; input_schema: unknown; group?: string }

// Strip the live-status fields off a server row to get the writable config PUT/POST expect. The
// ONE place this mapping lives — two independent copies (store/mcp.ts + McpPanel.tsx) is how a
// trust or pin toggle silently wiped `cwd`/`connect_timeout`/`call_timeout` (I3): both omitted
// the same four fields, so both need fixing at once, which duplication makes easy to miss.
export function mcpServerToConfig(s: McpServer): McpServerConfig {
  return {
    name: s.name,
    transport: s.transport,
    command: s.command,
    args: s.args,
    env: s.env,
    url: s.url,
    auth: s.auth,
    trusted: s.trusted,
    pinned: s.pinned ?? [],
    enabled: s.enabled,
    project_id: s.project_id ?? '',
    cwd: s.cwd ?? '',
    connect_timeout: s.connect_timeout ?? null,
    call_timeout: s.call_timeout ?? null,
  }
}

export type Provider = { id: string; name: string; base_url: string; reachable: boolean; models: string[] }
export type ModelStatus = { ready: boolean; reason: 'ok' | 'no_model' | 'unreachable' | 'model_error'; base_url: string; model: string }

export { API }
