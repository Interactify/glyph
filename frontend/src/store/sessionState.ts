import { create } from 'zustand'
import type { BillRow, LeftProcess, LeftResult, LeftState, SecondOpinionReview, ServerEvent, Stamp } from '../lib/events'
import type { SpokenBehaviour } from '../lib/api'
import type { TimelineItem, JoinSnapshot } from '../lib/api'
import { flushAllBatchers } from '../lib/frameBatch'
import {
  describeStreamingWrite, parseCompletedFileWrite, parseStreamingFileCall, utf8Bytes,
  type ParsedFileWrite,
} from '../lib/streamFileWrite'

/** One more time behaviour `name` spoke, summed into a first-spoken-first tally. */
function tallySpoken(prev: SpokenBehaviour[], name: string, tokens: number): SpokenBehaviour[] {
  const i = prev.findIndex((b) => b.name === name)
  return i < 0
    ? [...prev, { name, count: 1, tokens }]
    : prev.map((b, j) => (j === i ? { ...b, count: b.count + 1, tokens: b.tokens + tokens } : b))
}

export type Message = {
  id: string
  // 'lead' is the coordinator's own word at a task boundary (older sessions: the project lead's),
  // deliberately not 'note'. A note is Glyph telling you what it did; this is somebody telling you
  // what they make of it, in a stream that produced 2,582 raw thoughts from 95 sub-agents.
  // 'subagent' is one finished sub-agent, as ONE line: what it did and how long it took. The
  // detail is a click away — a run produced 2,582 raw thoughts from 95 of them, and a thread you
  // can open is the difference between following the work and drowning in it.
  // 'left_running' is the card for programs a run left running; refId is its message id.
  role: 'user' | 'assistant' | 'error' | 'learned' | 'note' | 'thought' | 'tool' | 'lead' | 'subagent'
    | 'left_running'
  content: string
  tool?: string
  args?: string
  summary?: string
  // `landing`: a plan task's sub-agent that finished on its branch and waits its turn to land
  status?: 'running' | 'landing' | 'done' | 'error' | 'stopped'
  ms?: number
  refId?: string        // subagent: which delegation this line opens
  task?: string        // lead: which task the comment was about
  outcome?: string     // lead: done | blocked | split | rescued
  halt?: boolean       // lead: it stopped the run here
  procs?: LeftProcess[]   // left_running: what is still running
  leftState?: LeftState   // left_running: open until the person answers
  leftResult?: LeftResult // left_running: what stopping did
  url?: string // for browser tool rows: the page URL, shown on its own line
  at?: number // epoch ms when this happened (for the timestamp shown in the UI)
  reasoning?: string // chain-of-thought for assistant messages (reasoning models)
  result?: Record<string, unknown> // full tool result, for the expandable action view
  hasShot?: boolean // tool: this step took a screenshot, saved under the tool call's id
  hasVideo?: boolean // tool: this step rendered a video, saved under the tool call's id
  progress?: string // tool: how far a RUNNING call has got ("step 12/40"); dropped once it returns
  waiting?: boolean // tool: a background delegate that has not begun (its progress says on what)
  nodeId?: string   // subagent: the plan task it works on (its worker or its verification), from the server
  playbook?: string // subagent: the playbook it runs under (research, review, …) — only when the server sent one
  branch?: string   // subagent: the branch a concurrent turn's writer worked on, in its own worktree
  review?: SecondOpinionReview // subagent: a second opinion's outcome, shown on the report it checked
  answerDigest?: string        // subagent: a second opinion's anchor — the digest of the answer it checks
  callId?: string              // subagent: the `delegate` call that started it — that call's row is this one
  delegationId?: string        // note: the sub-agent that raised it (a second opinion's own note)
  attachments?: { name: string; kind: string }[] // ephemeral files dropped with a user message (display only)
}

export type ActivityRow = {
  id: string
  tool: string
  args: string
  // `stopped`: the run ended while this step still read as running — it never returned.
  status: 'running' | 'done' | 'error' | 'stopped'
  summary: string
  result?: Record<string, unknown>
  ms?: number
  at?: number // epoch ms when the action started (for the timestamp shown in the UI)
  delegation_id?: string | null
  hasShot?: boolean
  hasVideo?: boolean
}

//: `stopped` is set by the client, never by the agent: the run ended while this step still read as
//: running. The agent lays out its plan with the `plan` tool and is meant to call it again to tick
//: items off; when it does not — it timed out, errored, or went and did the work directly — the card
//: otherwise showed a play icon on step 1 of 7 forever, on a session that had finished and delivered.
/** The agent's own step list. `plan` is what the tool was called before it was renamed, and older
 *  sessions are rehydrated with that name. */
export const isChecklist = (tool?: string) => tool === 'checklist' || tool === 'plan'

export type PlanStep = { text: string; status: 'pending' | 'active' | 'done' | 'stopped' }

// Cockpit console log entry types
// Each entry carries a stable monotonic `logId` so React can use it as a key,
// avoiding key-shift flicker when the log is front-trimmed (slice(-200)).
export type CockpitPhaseEntry     = { logId: number; kind: 'phase';     phase: string; title: string; model: string }
export type CockpitReasoningEntry = { logId: number; kind: 'reasoning'; text: string }
export type CockpitAssistantEntry = { logId: number; kind: 'assistant'; text: string }
export type CockpitToolEntry      = { logId: number; kind: 'tool'; id: string; tool: string; status: 'running' | 'done' | 'error' | 'stopped'; ms?: number; summary?: string }
export type CockpitLogEntry = CockpitPhaseEntry | CockpitReasoningEntry | CockpitAssistantEntry | CockpitToolEntry

export type CurrentActivity = { phase: string; title: string; model: string; node_id: string
  /** the task's latest worker sub-agent when this phase was announced ('' for none) — a new attempt
   *  is one whose phase came after that worker, and whose own worker has not started yet */
  workerBefore?: string
  /** the titles of the other tasks running at the same time (a wave); absent when it runs alone */
  running?: string[] }

export type FileWrite = {
  path: string
  folder: string
  name: string
  content: string
  bytes: number
  status: 'writing' | 'done' | 'error'
  at: number
}

// Counts for the cockpit header: number of captured files + total bytes.
export function fileCounts(files: FileWrite[]): { count: number; bytes: number } {
  return { count: files.length, bytes: files.reduce((n, f) => n + f.bytes, 0) }
}

// Build a FileWrite from a `files` tool call's args_raw. Returns null (skip the row) for
// non-writes (read/list/edit — no string content) or unparseable args. NEVER throws.
function fileWriteFromArgs(argsRaw: string, at: number): FileWrite | null {
  const a = safeParse(argsRaw)
  if (!a) return null
  const action = a.action
  if (action !== 'write' && action !== 'append') return null
  const path = a.path
  const content = a.content
  if (typeof path !== 'string' || typeof content !== 'string') return null
  const folder = path.split('/').slice(0, -1).join('/')
  const name = path.split('/').pop() || path
  let bytes: number
  try { bytes = new Blob([content]).size } catch { bytes = content.length }
  return { path, folder, name, content, bytes, status: 'writing', at }
}

export type StreamingWriteDraft = {
  index: number
  id: string
  tool: string
  argsRaw: string
  parsed: ParsedFileWrite | null
  startedAt: number
}

const COCKPIT_LOG_CAP = 200
const STREAM_CAP = 4000
const STREAM_WRITE_ARGS_CAP = 200_000

export type SubagentNow = { kind: 'step' | 'thinking' | 'writing'; stepId?: string; text: string; seq: number }

export type Slice = {
  subagentStart?: Record<string, number>
  subagentTask?: Record<string, string>
  // What each sub-agent is saying and thinking RIGHT NOW. During a plan run every token is a
  // sub-agent's, and filtering them out of the conversation's draft left the live view as
  // "agent thinking…" and a counter, for hours. The stream belongs to the sub-agent, so it is
  // kept per sub-agent and shown in its own row.
  subagentDraft?: Record<string, string>
  subagentReasoning?: Record<string, string>
  // What each sub-agent is doing THIS MOMENT, for the line under a collapsed row: a step running, or
  // the thinking after it. `seq` moves on each change of state and NOT on each token, so the line can
  // slide a new step in without re-animating a thought forty times a second.
  subagentNow?: Record<string, SubagentNow>
  messages: Message[]
  draft: string
  reasoningDraft: string // live chain-of-thought being streamed
  running: boolean
  model: string
  runStartedAt: number
  // When the session stepped into working (the status bar's run clock): set on the step into
  // `running` — or by the main run starting when no status said so — and kept through a sub-agent's
  // run, a nudge run and a plan resuming from a phase stop, since all of those are the same piece of
  // work to the person. 0 = not known (a session reopened mid-run has no start to show).
  workingSince?: number
  currentTask: string
  used: number
  limit: number
  // The meter's denominator when set (agent/context_budget.py), the run's peak, and whether `used`
  // is a resting reading (what the next run starts with) rather than a live one.
  budget: number
  peak: number
  resting: boolean
  contextLabel: string  // what the context window currently IS (deep research phase), for the bar
  // What the latest prompt was made of (the meter's popover). Replaced with every context_usage, so
  // it always itemises the same prompt the bar measures — empty where no run built one.
  bill: BillRow[]
  // Which behaviours spoke this run (sub-agents' included, as the meter's are), first-spoken first,
  // summed by name. Emptied when the session starts working (session_status goes to `running` from
  // anything else) — not on a top-level run_started: a plan run's leaf retry is said before its
  // run starts, and the engine's follow-up nudge runs are part of the person's run, not new ones.
  spoken: SpokenBehaviour[]
  // The same tally per sub-agent, as this tab saw it live — merged with what the server has written
  // for an opened sub-agent, whose rows only land when its run flushes.
  spokenBy?: Record<string, SpokenBehaviour[]>
  // The last session_status this tab saw, so the tally resets on the step INTO running only.
  lastStatus?: string
  tokensIn: number   // cumulative prompt tokens processed this session (the meter)
  tokensOut: number  // cumulative completion tokens
  activity: ActivityRow[]
  plan: PlanStep[]
  loaded: boolean // DB history fetched
  // Cockpit live console state (ephemeral — not persisted/rehydrated)
  currentActivity: CurrentActivity | null
  cockpitLog: CockpitLogEntry[]
  // Loop circuit-breaker progress (null when no loop suspected or run ended)
  loopProgress: { count: number; limit: number } | null
  // Computer use: the app this conversation operates right now ('' = none). Live only (computer_status),
  // seeded from GET /api/computer/status on select; a top-level run_finished clears it.
  operating: string
  // File-activity model for the IDE cockpit (ephemeral, per current run/task)
  files: FileWrite[]
  fileIx: Record<string, number>  // tool-call id → index into files (for status transitions)
  streamFileIx?: Record<string, number> // `${delegation_id || ''}#${index}` → index into files while streaming
  // Live streaming file-write tool calls (from `tool_call_delta` while the LLM writes a file).
  streamingWrites: StreamingWriteDraft[]
  subagentStreamingWrites?: Record<string, StreamingWriteDraft[]>
  // Recently completed (or finishing) file writes per running sub-agent so the live card in the
  // main conversation settles into a compact expandable 1-line receipt instead of vanishing.
  subagentRecentWrites?: Record<string, ActivityRow[]>
  // Running tail of assistant+reasoning token deltas for the current task (ephemeral, capped).
  // The primary "still alive" signal for the IDE cockpit's stream ticker between file writes.
  streamBuffer: string
  // The hub's stamp on the last event applied (backend glyph/live.py): which server process, and
  // how far. A join compares it with what the server has written to decide whether this tab can
  // carry on from where it is or must rebuild.
  epoch?: string
  lastSeq?: number
  // How much of the server's current folded token entry this tab has applied: the same unbroken
  // run of seqs, same kind and voice, that glyph/live.py folds into one tail entry. A join whose
  // tail entry started before `lastSeq` and grew after it carries on by cutting `chars` off it.
  foldRun?: { key: string; seq: number; chars: number } | null
  // Socket events for this session held while a join's read is in flight; null = not joining.
  joinBuffer?: (ServerEvent & Stamp & { session_id?: string })[] | null
}

export const EMPTY_SLICE: Slice = {
  messages: [],
  draft: '',
  reasoningDraft: '',
  running: false,
  model: '',
  runStartedAt: 0,
  currentTask: '',
  used: 0,
  limit: 0,
  budget: 0,
  peak: 0,
  resting: false,
  contextLabel: '',
  bill: [],
  spoken: [],
  tokensIn: 0,
  tokensOut: 0,
  activity: [],
  plan: [],
  loaded: false,
  currentActivity: null,
  cockpitLog: [],
  loopProgress: null,
  operating: '',
  files: [],
  fileIx: {},
  streamFileIx: {},
  streamingWrites: [],
  subagentStreamingWrites: {},
  subagentRecentWrites: {},
  streamBuffer: '',
}

let counter = 0
const nextId = () => `m${++counter}`

// Monotonic counter for stable cockpit log entry keys (used as React keys to avoid
// key-shift flicker when the log is front-trimmed).
let logCounter = 0
const nextLogId = () => ++logCounter

// DB timestamps are UTC "YYYY-MM-DD HH:MM:SS" (SQLite datetime('now')); parse to epoch ms.
export function dbTimeMs(s?: string): number | undefined {
  if (!s) return undefined
  const t = Date.parse(s.replace(' ', 'T') + 'Z')
  return Number.isNaN(t) ? undefined : t
}

function safeParse(s?: string | null): Record<string, unknown> | undefined {
  if (!s) return undefined
  try { return JSON.parse(s) as Record<string, unknown> } catch { return undefined }
}

function looksLikeToolCall(text: string): boolean {
  const t = text.trim()
  if (!t.startsWith('{') && !t.startsWith('```')) return false
  return /"(name|tool|arguments|parameters)"\s*:/.test(t)
}

type State = {
  slices: Record<string, Slice>
  get: (id: string) => Slice
  ensureHistory: (id: string, rows: { role: string; content: string; created_at?: string }[]) => void
  rehydrate: (id: string, items: TimelineItem[]) => void
  /** Hold this session's socket events until `join` (or `cancelJoin`) — a read is in flight. */
  beginJoin: (id: string) => void
  join: (id: string, j: JoinSnapshot) => void
  /** The read failed: apply what was held, as it would have been. */
  cancelJoin: (id: string) => void
  markRunningIf: (id: string, running: boolean) => void
  /** Computer use: which app this conversation operates, as GET /api/computer/status says. */
  setOperating: (id: string, app: string) => void
  addUserMessage: (id: string, text: string, attachments?: { name: string; kind: string }[]) => void
  addNote: (id: string, text: string) => void
  truncateFrom: (id: string, messageId: string) => void
  handleEvent: (e: ServerEvent & { session_id?: string }) => void
  /** Several events, in order, applied in a single store update. */
  handleEvents: (events: (ServerEvent & { session_id?: string })[]) => void
}

// What to call a sub-agent whose delegation predates the title column — 773 of them exist. The
// prompt is built as [orientation][ownership] title, body, "Acceptance criterion: …", so the title
// is the last short single-line block before the acceptance. Checked against every delegation in a
// real database: 773 of 773 produced a readable label, 594 of them distinct. A display fallback
// only — nothing is written back, because this is read from a shape, not recorded.
export function labelFromPrompt(task?: string): string {
  const blocks = (task || '').split('\n\n').map((b) => b.trim())
  const end = blocks.findIndex((b) => b.startsWith('Acceptance criterion:'))
  // No acceptance block means nothing was prepended — the prompt IS the task, so read the front.
  if (end < 0) return (blocks[0] || '').split('\n')[0].slice(0, 80)
  // Otherwise walk back from the acceptance: title, body, acceptance. The body runs long and the
  // prepended blocks are multi-line, so the last short single line before it is the title.
  for (let i = end - 1; i >= 0; i--) {
    const b = blocks[i]
    if (b && !b.includes('\n') && b.length <= 120) return b
  }
  return (blocks[0] || '').split('\n')[0].slice(0, 80)
}

// Sub-agent rows the end of a run left claiming to be running. `stopped` rather than `error` for
// the same reason the plan executor gives a stranded step its own status: it did not fail and it
// did not finish. Left as `running` the line reads "working…" for ever, and an opened row re-polls
// the server every five seconds indefinitely for a sub-agent that is not running.
// Thinking is kept as its END — that is where the sub-agent is now — and bounded, because this runs on
// every token of a run that can last days.
const NOW_CAP = 600

function nowStep(prev: SubagentNow | undefined, stepId: string): SubagentNow {
  return { kind: 'step', stepId, text: '', seq: (prev?.seq ?? 0) + 1 }
}

function nowThinking(prev: SubagentNow | undefined, delta: string): SubagentNow {
  if (prev?.kind === 'thinking') {
    return { ...prev, text: (prev.text + delta).slice(-NOW_CAP) }   // same stretch: same seq
  }
  return { kind: 'thinking', text: delta.slice(-NOW_CAP), seq: (prev?.seq ?? 0) + 1 }
}

function nowWriting(prev: SubagentNow | undefined, text: string): SubagentNow {
  if (prev?.kind === 'writing') {
    return { ...prev, text }  // same stretch: same seq (no animation jitter per chunk)
  }
  return { kind: 'writing', text, seq: (prev?.seq ?? 0) + 1 }
}

function upsertStreamingWrite(
  list: readonly StreamingWriteDraft[],
  e: { index: number; id: string; tool: string; args_delta: string; reset?: boolean },
  now: number,
): { list: StreamingWriteDraft[]; draft: StreamingWriteDraft } {
  const idx = list.findIndex((d) => d.index === e.index)
  const prev = idx >= 0 && !e.reset ? list[idx] : null
  const nextRaw = ((prev ? prev.argsRaw : '') + (e.args_delta || '')).slice(0, STREAM_WRITE_ARGS_CAP)
  const tool = e.tool || prev?.tool || ''
  const id = e.id || prev?.id || `call_${e.index}`
  const parsed = parseStreamingFileCall(tool, nextRaw)
  const draft: StreamingWriteDraft = {
    index: e.index,
    id,
    tool,
    argsRaw: nextRaw,
    parsed,
    startedAt: prev ? prev.startedAt : now,
  }
  const next = list.slice()
  if (idx >= 0) next[idx] = draft
  else next.push(draft)
  return { list: next, draft }
}

function dropStreamingWrite(list: readonly StreamingWriteDraft[], callId: string): StreamingWriteDraft[] {
  if (list.length === 0) return list as StreamingWriteDraft[]
  const byId = list.filter((d) => d.id !== callId)
  return byId.length < list.length ? byId : []
}

// A run that ended leaves nothing working — nor anything waiting to land: that landing never came.
const unsettled = (m: Message) => (m.role === 'subagent' || m.role === 'tool')
  && (m.status === 'running' || (m.role === 'subagent' && m.status === 'landing'))

function settleSubagents(messages: Message[]): Message[] {
  if (!messages.some(unsettled)) return messages
  // A tool row too: a run that ended while one of its steps read as running never got that step's
  // result, and the row said "running" — with a pulse — for as long as the tab stayed open.
  return messages.map((m) => (unsettled(m) ? { ...m, status: 'stopped' as const } : m))
}

/** Steps still reading as running when what ran them has ended — for everything (`all`), or for one
 *  sub-agent. They never returned; they are stopped, not done and not still going. */
function settleSteps(s: Slice, delegationId: string | null): Pick<Slice, 'activity' | 'cockpitLog'> {
  const mine = (d?: string | null) => delegationId === null || d === delegationId
  const activity = s.activity.some((r) => r.status === 'running' && mine(r.delegation_id))
    ? s.activity.map((r) => (r.status === 'running' && mine(r.delegation_id) ? { ...r, status: 'stopped' as const } : r))
    : s.activity
  const ids = delegationId === null ? null : new Set(activity.filter((r) => r.delegation_id === delegationId).map((r) => r.id))
  const cockpitLog = s.cockpitLog.some((e) => e.kind === 'tool' && e.status === 'running' && (!ids || ids.has(e.id)))
    ? s.cockpitLog.map((e) => (e.kind === 'tool' && e.status === 'running' && (!ids || ids.has(e.id))
        ? { ...e, status: 'stopped' as const } : e))
    : s.cockpitLog
  return { activity, cockpitLog }
}

/** What one server event does to one session's slice. Pure but for the ids and clocks it stamps;
 *  `handleEvent` and `handleEvents` both run every event through this, so a batch and the same
 *  events one by one cannot drift apart. */
export function reduceSlice(s: Slice, e: ServerEvent & { session_id?: string }): Slice {
  switch (e.type) {
    case 'run_started': {
      const since = !e.delegation_id && !s.workingSince ? { workingSince: Date.now() } : {}
      // A sub-agent's run starting is not the orchestrator's: its live answer, main model label,
      // and current task stay as they were — a background sub-agent starts while the orchestrator
      // is mid-sentence or waiting (see tool_call_start). Without guarding `model`, a worker on a
      // different model (e.g. Qwen on Node 2) overwrote the main strip row's label for the rest
      // of the orchestrator's run.
      const drafts = e.delegation_id
        ? {
            subagentStreamingWrites: { ...(s.subagentStreamingWrites || {}), [e.delegation_id]: [] },
            subagentRecentWrites: { ...(s.subagentRecentWrites || {}), [e.delegation_id]: [] },
          }
        : { draft: '', reasoningDraft: '', streamingWrites: [], subagentRecentWrites: {} }
      const mainMeta = e.delegation_id
        ? {}
        : { currentTask: e.task, model: e.model || s.model, contextLabel: '' }
      const base = { ...s, ...since, running: true, ...drafts, ...mainMeta, plan: [], runStartedAt: Date.now(),
                     loopProgress: null, files: [], fileIx: {}, streamFileIx: {}, streamBuffer: '' }
      // Sub-agent (delegation) run boundaries must NOT wipe the cockpit — only the top-level
      // run does. Each plan leaf/verifier emits its own run_started (tagged with delegation_id);
      // clearing currentActivity/cockpitLog there erased the activity set by activity_phase and
      // suppressed the leaf's streamed output (the "Waiting for activity/output" bug).
      return e.delegation_id ? base : { ...base, currentActivity: null, cockpitLog: [] }
    }
    case 'activity_phase': {
      let workerBefore = ''
      for (let i = s.messages.length - 1; i >= 0; i--) {
        const m = s.messages[i]
        if (m.role === 'subagent' && m.refId && m.nodeId === e.node_id && !m.refId.startsWith('verify-')) {
          workerBefore = m.refId
          break
        }
      }
      const currentActivity: CurrentActivity = { phase: e.phase, title: e.title, model: e.model, node_id: e.node_id, workerBefore,
                                                 ...(e.running && e.running.length ? { running: e.running } : {}) }
      const header: CockpitPhaseEntry = { logId: nextLogId(), kind: 'phase', phase: e.phase, title: e.title, model: e.model }
      const newLog = [...s.cockpitLog, header].slice(-COCKPIT_LOG_CAP)
      return { ...s, currentActivity, cockpitLog: newLog, streamBuffer: '' }
    }
    case 'assistant_token': {
      // The draft is the ORCHESTRATOR's message being composed. A sub-agent's tokens arrive
      // through the same socket; appending them makes the conversation appear to be typing
      // somebody else's reasoning. They still feed the cockpit and the stream buffer, which
      // is where watching a sub-agent think belongs.
      const newDraft = e.delegation_id ? s.draft : s.draft + e.delta
      const subDraft = e.delegation_id
        ? { ...(s.subagentDraft || {}),
            [e.delegation_id]: ((s.subagentDraft || {})[e.delegation_id] || '' + '').concat(e.delta).slice(-STREAM_CAP) }
        : s.subagentDraft
      const subNow = e.delegation_id
        ? { ...(s.subagentNow || {}),
            [e.delegation_id]: nowThinking((s.subagentNow || {})[e.delegation_id], e.delta) }
        : s.subagentNow
      // Cockpit: coalesce into last assistant entry, or push new one
      let newLog = s.cockpitLog
      if (s.currentActivity !== null) {
        const last = newLog.length > 0 ? newLog[newLog.length - 1] : null
        if (last && last.kind === 'assistant') {
          const updated: CockpitAssistantEntry = { logId: last.logId, kind: 'assistant', text: last.text + e.delta }
          newLog = [...newLog.slice(0, -1), updated]
        } else {
          newLog = [...newLog, { logId: nextLogId(), kind: 'assistant' as const, text: e.delta }]
        }
        newLog = newLog.slice(-COCKPIT_LOG_CAP)
      }
      return { ...s, draft: newDraft, cockpitLog: newLog, subagentDraft: subDraft, subagentNow: subNow,
               streamBuffer: (s.streamBuffer + e.delta).slice(-STREAM_CAP) }
    }
    case 'reasoning_token': {
      // Same as the draft above: a sub-agent's chain-of-thought is not the orchestrator's.
      const newReasoningDraft = e.delegation_id ? s.reasoningDraft : s.reasoningDraft + e.delta
      const subNowR = e.delegation_id
        ? { ...(s.subagentNow || {}),
            [e.delegation_id]: nowThinking((s.subagentNow || {})[e.delegation_id], e.delta) }
        : s.subagentNow
      const subReasoning = e.delegation_id
        ? { ...(s.subagentReasoning || {}),
            [e.delegation_id]: ((s.subagentReasoning || {})[e.delegation_id] || '').concat(e.delta).slice(-STREAM_CAP) }
        : s.subagentReasoning
      // Cockpit: coalesce into last reasoning entry, or push new one
      let newLog = s.cockpitLog
      if (s.currentActivity !== null) {
        const last = newLog.length > 0 ? newLog[newLog.length - 1] : null
        if (last && last.kind === 'reasoning') {
          const updated: CockpitReasoningEntry = { logId: last.logId, kind: 'reasoning', text: last.text + e.delta }
          newLog = [...newLog.slice(0, -1), updated]
        } else {
          newLog = [...newLog, { logId: nextLogId(), kind: 'reasoning' as const, text: e.delta }]
        }
        newLog = newLog.slice(-COCKPIT_LOG_CAP)
      }
      return { ...s, reasoningDraft: newReasoningDraft, cockpitLog: newLog,
               subagentReasoning: subReasoning, subagentNow: subNowR,
               streamBuffer: (s.streamBuffer + e.delta).slice(-STREAM_CAP) }
    }
    case 'tool_call_delta': {
      const now = Date.now()
      const did = e.delegation_id || null
      let streamingWrites = s.streamingWrites
      let subagentStreamingWrites = s.subagentStreamingWrites
      let subagentNow = s.subagentNow
      let draft: StreamingWriteDraft
      if (did) {
        const prevMap = s.subagentStreamingWrites || {}
        const res = upsertStreamingWrite(prevMap[did] || [], e, now)
        draft = res.draft
        subagentStreamingWrites = { ...prevMap, [did]: res.list }
        if (draft.parsed) {
          subagentNow = {
            ...(s.subagentNow || {}),
            [did]: nowWriting((s.subagentNow || {})[did], describeStreamingWrite(draft.parsed)),
          }
        }
      } else {
        const res = upsertStreamingWrite(s.streamingWrites, e, now)
        draft = res.draft
        streamingWrites = res.list
      }
      // Feed live `write`/`append` progress into the IDE cockpit's file list as well so it
      // streams character-by-character before `tool_call_start` arrives.
      let files = s.files
      let streamFileIx = s.streamFileIx || {}
      const p = draft.parsed
      if (p && (p.kind === 'write' || p.kind === 'append') && p.path) {
        const key = `${did || ''}#${e.index}`
        const existingIx = streamFileIx[key]
        const row: FileWrite = {
          path: p.path,
          folder: p.folder,
          name: p.name,
          content: p.content,
          bytes: utf8Bytes(p.content),
          status: 'writing',
          at: draft.startedAt,
        }
        if (existingIx != null && files[existingIx] && files[existingIx].status === 'writing') {
          files = files.slice()
          files[existingIx] = row
        } else {
          streamFileIx = { ...streamFileIx, [key]: files.length }
          files = [...files, row]
        }
      }
      return { ...s, streamingWrites, subagentStreamingWrites, subagentNow, files, streamFileIx }
    }
    case 'tool_call_start': {
      // The orchestrator's own step ends its narration AND this turn's reasoning: both are kept
      // chronologically right above the step they led to (and folded cleanly by workFold once an
      // answer lands) so reasoning never vanishes or gets overwritten by the next turn.
      // A SUB-AGENT's step ends nothing here — a background sub-agent works while the
      // orchestrator streams its answer, and flushing on its steps chopped that answer into a dozen
      // mid-word thoughts shown above the same answer in full (16/10).
      const own = !e.delegation_id
      const thought = own ? s.draft.trim() : ''
      const keepThought = thought.length > 0 && !looksLikeToolCall(thought)
      const reasoning = own ? s.reasoningDraft.trim() : ''
      const now = Date.now()
      const extra: Message[] = []
      if (keepThought || reasoning) {
        extra.push({
          id: nextId(),
          role: 'thought',
          content: keepThought ? thought : '',
          ...(reasoning ? { reasoning } : {}),
          at: now,
        })
      }
      // The checklist is shown as the checklist card, not in the inline log — and a
      // SUB-AGENT's step is not a line in this conversation at all. It still reaches the right
      // rail (activity, below) and its own thread; one real session had 7,004 of them against
      // 2,569 from every main run in the database put together.
      if (!isChecklist(e.tool) && !e.delegation_id) {
        extra.push({ id: nextId(), role: 'tool', content: '', refId: e.id,
                     tool: e.tool, args: e.args_raw, status: 'running', at: now })
      }
      // A sub-agent's checklist is one of its steps like any other: it belongs in its own thread,
      // not on the conversation's card (below).
      const activity =
        isChecklist(e.tool) && !e.delegation_id
          ? s.activity
          : [...s.activity, { id: e.id, tool: e.tool, args: e.args_raw, status: 'running' as const, summary: '', at: now, delegation_id: e.delegation_id ?? null }]
      // Cockpit: push tool entry
      let newLog = s.cockpitLog
      if (s.currentActivity !== null) {
        const toolEntry: CockpitToolEntry = { logId: nextLogId(), kind: 'tool', id: e.id, tool: e.tool, status: 'running' }
        newLog = [...newLog, toolEntry].slice(-COCKPIT_LOG_CAP)
      }
      // File-activity model: capture a `files` write (path+content) as a FileWrite row.
      // If `tool_call_delta` already created a live writing row for this path, upgrade it in place
      // instead of duplicating it.
      let files = s.files
      let fileIx = s.fileIx
      let streamFileIx = s.streamFileIx || {}
      if (e.tool === 'files') {
        const fw = fileWriteFromArgs(e.args_raw, now)
        if (fw) {
          const prefix = `${e.delegation_id || ''}#`
          const matchKey = Object.keys(streamFileIx).find((k) => {
            if (!k.startsWith(prefix)) return false
            const ix = streamFileIx[k]
            return files[ix] && files[ix].status === 'writing' && files[ix].path === fw.path
          })
          if (matchKey != null) {
            const ix = streamFileIx[matchKey]
            files = files.slice()
            files[ix] = { ...fw, at: files[ix].at }
            fileIx = { ...fileIx, [e.id]: ix }
            const { [matchKey]: _drop, ...restStream } = streamFileIx
            streamFileIx = restStream
          } else {
            fileIx = { ...fileIx, [e.id]: files.length }
            files = [...files, fw]
          }
        }
      }
      // Drop the live streaming draft now that the real tool_call_start has arrived.
      const streamingWrites = !e.delegation_id ? dropStreamingWrite(s.streamingWrites, e.id) : s.streamingWrites
      const subagentStreamingWrites = e.delegation_id && s.subagentStreamingWrites?.[e.delegation_id]?.length
        ? { ...s.subagentStreamingWrites, [e.delegation_id]: dropStreamingWrite(s.subagentStreamingWrites[e.delegation_id], e.id) }
        : s.subagentStreamingWrites
      // For a sub-agent's file write/append/edit, keep a compact receipt in the active view so the
      // live card smoothly settles into a 1-line expandable row instead of vanishing.
      let subagentRecentWrites = s.subagentRecentWrites
      if (e.delegation_id && parseCompletedFileWrite(e.tool, e.args_raw)) {
        const prev = (s.subagentRecentWrites || {})[e.delegation_id] || []
        const receipt: ActivityRow = {
          id: e.id, tool: e.tool, args: e.args_raw, status: 'running', summary: '', at: now, delegation_id: e.delegation_id,
        }
        subagentRecentWrites = {
          ...(s.subagentRecentWrites || {}),
          [e.delegation_id]: [...prev.filter((r) => r.id !== e.id), receipt].slice(-8),
        }
      }
      // A step starting is what that sub-agent is doing now — and it ENDS the thought before it,
      // exactly as the conversation's own draft ends at a tool call.
      const subNowStart = e.delegation_id
        ? { ...(s.subagentNow || {}),
            [e.delegation_id]: nowStep((s.subagentNow || {})[e.delegation_id], e.id) }
        : s.subagentNow
      return { ...s, draft: own ? '' : s.draft, reasoningDraft: own ? '' : s.reasoningDraft,
               messages: [...s.messages, ...extra], activity, cockpitLog: newLog,
               files, fileIx, streamFileIx, streamingWrites, subagentStreamingWrites, subagentRecentWrites,
               subagentNow: subNowStart }
    }
    case 'tool_call_result': {
      // Only the conversation's OWN checklist is its card. A sub-agent's used to land there too,
      // so during a plan run the card above the conversation read "Step 3 of 5" with whatever
      // the current sub-agent had listed for itself — which looked like the plan, and was not.
      if (isChecklist(e.tool) && !e.delegation_id) {
        const steps = ((e.result as any)?.steps as PlanStep[]) ?? s.plan
        return { ...s, plan: steps }
      }
      const status = e.ok ? ('done' as const) : ('error' as const)
      const res = e.result as { url?: string; new_url?: string } | undefined
      const url = res?.url || res?.new_url
      // Cockpit: mark tool entry done/error
      const newLog = s.cockpitLog.map((entry) =>
        entry.kind === 'tool' && entry.id === e.id
          ? { ...entry, status, ms: e.ms, summary: e.summary } as CockpitToolEntry
          : entry
      )
      // File-activity model: flip the matching FileWrite row's status.
      let files = s.files
      const ix = s.fileIx[e.id]
      if (ix != null && files[ix]) {
        files = files.slice()
        files[ix] = { ...files[ix], status: e.ok ? 'done' : 'error' }
      }
      // Update matching sub-agent file-write receipt (if any) with the finished status/result/ms.
      let subagentRecentWrites = s.subagentRecentWrites
      if (e.delegation_id && s.subagentRecentWrites?.[e.delegation_id]?.some((r) => r.id === e.id)) {
        subagentRecentWrites = {
          ...s.subagentRecentWrites,
          [e.delegation_id]: s.subagentRecentWrites[e.delegation_id].map((r) =>
            r.id === e.id
              ? { ...r, status, summary: e.summary, result: e.result, ms: e.ms, hasShot: !!e.has_screenshot, hasVideo: !!e.has_video }
              : r,
          ),
        }
      }
      return {
        ...s,
        // Scoped to tool rows: refId now names two different things — a tool event on a
        // 'tool' row, a delegation on a 'subagent' row — and only one of them is an id this
        // event knows anything about.
        messages: s.messages.map((m) =>
          m.role === 'tool' && m.refId === e.id
            ? { ...m, status, summary: e.summary, ms: e.ms ?? 0, url, result: e.result, hasShot: !!e.has_screenshot, hasVideo: !!e.has_video, waiting: false }
            : m,
        ),
        activity: s.activity.map((r) =>
          r.id === e.id ? { ...r, status, summary: e.summary, result: e.result, ms: e.ms, hasShot: !!e.has_screenshot, hasVideo: !!e.has_video } : r,
        ),
        cockpitLog: newLog,
        files,
        subagentRecentWrites,
      }
    }
    case 'tool_call_progress': {
      // A sub-agent's calls have no row in this conversation — and local models reuse ids
      // like `call_0`, so without this guard a sub-agent's progress could land on an
      // orchestrator row that happens to share its id. Only a row still running: a late
      // progress event must not reappear on a finished one.
      if (e.delegation_id) return s
      return {
        ...s,
        messages: s.messages.map((m) =>
          m.role === 'tool' && m.refId === e.id && m.status === 'running'
            ? { ...m, progress: e.text, waiting: !!e.waiting } : m,
        ),
      }
    }
    case 'assistant_message_complete': {
      // Internal control-signal messages (e.g. the STUCK sentinel) are captured server-side for
      // the executor/orchestrator — never render them raw. The turn still ends, so clear drafts.
      if (e.internal) return { ...s, draft: '', reasoningDraft: '', streamingWrites: [] }
      // A sub-agent's final message reaches us through the parent's emit. Rendering it as an
      // assistant message puts a sub-agent's words in the orchestrator's mouth; the text is
      // kept as the delegation's result and read from its own thread.
      // Nor is its end the orchestrator's: the orchestrator's live answer stays.
      if (e.delegation_id) {
        return s.subagentStreamingWrites?.[e.delegation_id]?.length
          ? { ...s, subagentStreamingWrites: { ...s.subagentStreamingWrites, [e.delegation_id]: [] } }
          : s
      }
      const ms = s.runStartedAt ? Date.now() - s.runStartedAt : undefined
      const reasoning = s.reasoningDraft || e.reasoning || undefined
      return { ...s, draft: '', reasoningDraft: '', streamingWrites: [],
               messages: [...s.messages, { id: nextId(), role: 'assistant', content: e.content, ms, reasoning, at: Date.now() }] }
    }
    case 'knowledge_used': {
      const parts: string[] = []
      if (e.skills.length) parts.push(e.skills.join(', '))
      if (e.memory) parts.push(`${e.memory} remembered facts`)
      if (parts.length === 0) return s
      return { ...s, messages: [...s.messages, { id: nextId(), role: 'learned', content: `Used: ${parts.join(' · ')}`, at: Date.now() }] }
    }
    case 'knowledge_learned': {
      const items = [...e.skills, ...e.memory]
      if (items.length === 0) return s
      return { ...s, messages: [...s.messages, { id: nextId(), role: 'learned', content: `Learned: ${items.join('; ')}`, at: Date.now() }] }
    }
    case 'context_usage':
      // The meter is the MAIN run's window. A sub-agent's reading (feat/parallel stamps its
      // delegation_id) is another window altogether; with several running at once, taking
      // the latest from anyone made the bar flick between them.
      if (e.delegation_id) return s
      return { ...s, used: e.used, limit: e.limit, budget: e.budget ?? 0, peak: e.peak ?? 0,
               resting: !!e.resting, contextLabel: e.label || '', bill: e.bill ?? [] }
    case 'token_usage':
      // Spend, not a reading: a sub-agent's tokens are this session's too, so they are added
      // whoever spent them — and token_usage never moves the context meter.
      return { ...s, tokensIn: s.tokensIn + (e.prompt || 0), tokensOut: s.tokensOut + (e.completion || 0) }
    case 'context_compressed':
      return { ...s, messages: [...s.messages, { id: nextId(), role: 'note', content: 'Context compressed' }] }
    case 'session_status':
      // The session starts working: "this run" starts clean. Only the tally — and only on
      // the step into running, so a repeated `running` mid-work wipes nothing. A plan that
      // resumes from a phase stop (`paused`) is the SAME run carrying on, so it keeps its tally.
      if (e.status === 'running') {
        return s.lastStatus === 'running' || s.lastStatus === 'paused'
          ? { ...s, lastStatus: e.status, workingSince: s.workingSince || Date.now() }
          : { ...s, spoken: [], lastStatus: e.status, workingSince: Date.now() }
      }
      // A process that was killed never sends run_finished, so nothing else closes out the
      // sub-agents it left behind: the line reads "working…" for ever and an opened row
      // re-polls every five seconds for something that is not running.
      // The run clock stops with the work; a phase stop (`paused`) is the same work resting.
      // And nothing is thinking any more, whatever started last. `running` was only ever cleared by
      // a TOP-LEVEL run_finished, while every run_started sets it — so a judge that runs after the
      // run's own end (the second opinion: its run_started carries a delegation_id, its
      // run_finished settles nothing) turned "thinking…" back on and nothing turned it off: 268s and
      // climbing on a finished session, until a reload. The server's word that the session is no
      // longer working is the one signal every path ends with. `queued` included: the engine only
      // says it for a session whose run is NOT going (enqueue asks `_is_running`; a plan round says
      // it from its own end), so it means waiting in the queue — nothing is thinking, and this
      // branch already stopped the clock and settled the rows for it. `paused` too: the work rests.
      return { ...s, lastStatus: e.status, messages: settleSubagents(s.messages), ...settleSteps(s, null),
               workingSince: e.status === 'paused' ? s.workingSince : 0,
               running: false, draft: '', reasoningDraft: '', currentTask: '', loopProgress: null,
               streamingWrites: [], subagentStreamingWrites: {}, subagentRecentWrites: {}, streamFileIx: {},
               subagentDraft: {}, subagentReasoning: {}, subagentNow: {} }
    case 'behaviour_spoke': {
      const spoken = tallySpoken(s.spoken ?? [], e.name, e.tokens || 0)
      if (!e.delegation_id) return { ...s, spoken }
      const by = s.spokenBy ?? {}
      return { ...s, spoken,
               spokenBy: { ...by, [e.delegation_id]: tallySpoken(by[e.delegation_id] ?? [], e.name, e.tokens || 0) } }
    }
    case 'notice':
      // Whoever raised it. A notice is the run-health signal a person watches for — context
      // filling up, a loop caught, a retry — and hiding a sub-agent's behind a click hid
      // exactly the thing that tells you to look. Its thread keeps a copy. Who raised it rides
      // along: a second opinion's note is shown on the report it checked (lib/secondOpinion).
      return { ...s, messages: [...s.messages, { id: nextId(), role: 'note', content: e.message,
                                                 ...(e.delegation_id ? { delegationId: e.delegation_id } : {}) }] }
    case 'delegation_started': {
      // The row appears the moment work is handed over, so you can see who is on what while
      // it runs. It is the SAME row that later reports the outcome — a start note plus a
      // finish note is two lines per sub-agent, and there were 95 of them in one run.
      const task = e.task || `Sub-agent (${e.employee || 'member'})`
      const fields = {
        ...(e.node_id ? { nodeId: e.node_id } : {}),
        ...(e.playbook ? { playbook: e.playbook } : {}),
        ...(e.branch ? { branch: e.branch } : {}),
        ...(e.answer_digest ? { answerDigest: e.answer_digest } : {}),
        ...(e.call_id ? { callId: e.call_id } : {}),
      }
      const had = s.messages.findIndex((m) => m.role === 'subagent' && m.refId === e.id)
      // A row that is already here keeps the start the timeline gave it: re-stamping it counted the
      // duration from the join.
      const subs = { subagentStart: { ...(s.subagentStart || {}),
                                      [e.id]: had >= 0 ? (s.subagentStart?.[e.id] ?? Date.now()) : Date.now() },
                     subagentTask: { ...(s.subagentTask || {}), [e.id]: task } }
      // A delegation's row is written BEFORE this event is said, and the event stays in the live
      // tail until the next flush: a join rebuilds the row from the timeline and then replays this
      // event, and the second row stayed "running" for good (complete updates only the first).
      if (had >= 0) {
        const messages = s.messages.slice()
        const row = messages[had]
        messages[had] = { ...row, ...fields, ...(row.status ? {} : { status: 'running' as const }) }
        return { ...s, ...subs, messages }
      }
      return { ...s, ...subs,
               messages: [...s.messages, { id: nextId(), role: 'subagent', content: task,
                                           refId: e.id, status: 'running', at: Date.now(), ...fields }] }
    }
    case 'delegation_landing': {
      // Finished, not landed: no longer working, not done either — and its report is known now.
      const at = s.messages.findIndex((m) => m.role === 'subagent' && m.refId === e.id)
      if (at < 0) return s
      const messages = s.messages.slice()
      messages[at] = { ...messages[at], status: 'landing', ...(e.result ? { summary: e.result } : {}) }
      return { ...s, messages }
    }
    case 'delegation_complete': {
      const { [e.id]: _d, ...restDraft } = s.subagentDraft || {}
      const { [e.id]: _r, ...restReasoning } = s.subagentReasoning || {}
      const { [e.id]: _n, ...restNow } = s.subagentNow || {}
      const { [e.id]: _w, ...restSw } = s.subagentStreamingWrites || {}
      const { [e.id]: _rw, ...restRw } = s.subagentRecentWrites || {}
      const began = (s.subagentStart || {})[e.id]
      const ms = began ? Date.now() - began : undefined
      // Three outcomes, because there are three: a run you stopped, or one that hit its
      // context budget, neither finished nor failed — and `ok` is a two-way answer to that.
      // A server that sends no status behaves exactly as it did.
      const status = (e.status === 'stopped' ? 'stopped'
        : e.status === 'error' || !e.ok ? 'error' : 'done') as 'done' | 'error' | 'stopped'
      const at = s.messages.findIndex((m) => m.role === 'subagent' && m.refId === e.id)
      if (at >= 0) {
        const messages = s.messages.slice()
        // What it reported, on the row itself: its thread is written after this, and until then
        // the report was nowhere on screen. A reload reads the same field from the database.
        messages[at] = { ...messages[at], ms, status, ...(e.result ? { summary: e.result } : {}),
                         ...(e.review ? { review: e.review } : {}),
                         ...(e.review?.answer ? { answerDigest: e.review.answer } : {}) }
        return { ...s, messages, subagentDraft: restDraft, subagentReasoning: restReasoning,
                 subagentNow: restNow, subagentStreamingWrites: restSw, subagentRecentWrites: restRw, ...settleSteps(s, e.id) }
      }
      // Nobody saw it start (a session rehydrated mid-run): it still gets its line.
      return { ...s, subagentStreamingWrites: restSw, subagentRecentWrites: restRw, ...settleSteps(s, e.id), messages: [...s.messages, {
        id: nextId(), role: 'subagent', content: (s.subagentTask || {})[e.id] || 'Sub-agent',
        refId: e.id, ms, status, at: Date.now(), ...(e.result ? { summary: e.result } : {}),
        ...(e.review ? { review: e.review } : {}),
        ...(e.review?.answer ? { answerDigest: e.review.answer } : {}),
      }] }
    }
    case 'left_running':
      return { ...s, messages: [...s.messages, { id: nextId(), role: 'left_running', content: '',
                                                 refId: e.id, procs: e.processes || [],
                                                 leftState: 'open', at: Date.now() }] }
    case 'left_running_update':
      return { ...s, messages: s.messages.map((m) => (m.role === 'left_running' && m.refId === e.id
        ? { ...m, leftState: e.state, leftResult: e.result || undefined } : m)) }
    case 'lead_note': {
      // An empty comment is a valid answer from the lead — "nothing worth saying" — and must
      // not become a message, or the thread turns into the log it exists to replace.
      const comment = (e.comment || '').trim()
      if (!comment) return s
      return { ...s, messages: [...s.messages, { id: nextId(), role: 'lead', content: comment,
                                                 task: e.task, outcome: e.outcome,
                                                 halt: !!e.halt, at: Date.now() }] }
    }
    case 'computer_status':
      return s.operating === (e.app || '') ? s : { ...s, operating: e.app || '' }
    case 'loop_progress':
      return { ...s, loopProgress: e.count > 0 ? { count: e.count, limit: e.limit } : null }
    case 'run_finished': {
      // A sub-agent's own run_finished settles nothing — the plan it belongs to carries on, and the
      // orchestrator's live answer (it may be mid-sentence) stays.
      if (e.delegation_id) {
        const { [e.delegation_id]: _w, ...restSw } = s.subagentStreamingWrites || {}
        const { [e.delegation_id]: _rw, ...restRw } = s.subagentRecentWrites || {}
        return { ...s, subagentStreamingWrites: restSw, subagentRecentWrites: restRw, ...settleSteps(s, e.delegation_id) }
      }
      const base = { ...s, draft: '', reasoningDraft: '', streamingWrites: [], subagentRecentWrites: {}, streamFileIx: {}, currentTask: '', loopProgress: null }
      // (A sub-agent finishing must not flip the main run's running flag off mid-plan, and for
      // the same reason must not settle the plan — that would freeze it the moment the first
      // delegated step returned.)
      // The run is over: no app is being operated for it any more (the server releases it too).
      base.operating = ''
      // Nothing is invented as done: a step that was running is recorded as stopped, and
      // pending steps stay pending. What the plan says then matches what happened.
      const plan = s.plan.some((p) => p.status === 'active')
        ? s.plan.map((p) => (p.status === 'active' ? { ...p, status: 'stopped' as const } : p))
        : s.plan
      // The run clock is NOT stopped here: the engine's nudge runs follow this one inside the
      // same queue item (run_finished → the nudge's run_started, no session_status between),
      // and to the person that is one piece of work. The terminal session_status stops it.
      // lastStatus moves off running/paused instead: if that terminal status is lost, the next
      // real `running` then counts as new work (a fresh clock and tally) rather than
      // inheriting this one's start.
      const lastStatus = s.lastStatus === 'running' || s.lastStatus === 'paused' ? 'finished' : s.lastStatus
      return { ...base, running: false, plan, lastStatus, messages: settleSubagents(base.messages),
               ...settleSteps(s, null) }
    }
    case 'run_error':
      // A sub-agent's failure is that sub-agent's: the plan that ran it carries on, so it must
      // not read the whole session as stopped, nor mark every other sub-agent stopped.
      if (e.delegation_id) {
        const { [e.delegation_id]: _w, ...restSw } = s.subagentStreamingWrites || {}
        const { [e.delegation_id]: _rw, ...restRw } = s.subagentRecentWrites || {}
        return { ...s, subagentStreamingWrites: restSw, subagentRecentWrites: restRw, ...settleSteps(s, e.delegation_id),
                 messages: [...s.messages, { id: nextId(), role: 'error', content: e.message }] }
      }
      return { ...s, running: false, draft: '', reasoningDraft: '', streamingWrites: [], subagentStreamingWrites: {},
               subagentRecentWrites: {}, streamFileIx: {}, currentTask: '', workingSince: 0, operating: '',
               messages: [...settleSubagents(s.messages),
                          { id: nextId(), role: 'error', content: e.message }],
               ...settleSteps(s, null) }
    default:
      return s
  }
}

type History = { messages: Message[]; activity: ActivityRow[]; plan?: PlanStep[]; began: Record<string, number> }

/** A second opinion's recorded outcome and the answer it checked, or nothing: an unreadable one is
 *  not invented. A row still running — or one that failed or was stopped — has only its answer. */
function reviewOf(json?: string | null): { review?: SecondOpinionReview; answerDigest?: string } {
  const r = safeParse(json) as Partial<SecondOpinionReview> | undefined
  if (!r || typeof r !== 'object') return {}
  const str = (v: unknown) => (typeof v === 'string' ? v : '')
  return {
    ...(str(r.answer) ? { answerDigest: str(r.answer) } : {}),
    ...('verdict' in r ? { review: { verdict: str(r.verdict), label: str(r.label), review: str(r.review),
                                     warning: str(r.warning), ...(str(r.answer) ? { answer: str(r.answer) } : {}) } } : {}),
  }
}

/** The conversation as the server recorded it (GET /sessions/{id}/timeline), rebuilt into rows. */
function historyFromTimeline(items: TimelineItem[]): History {
  const messages: Message[] = []
  const activity: ActivityRow[] = []
  const began: Record<string, number> = {}
  let plan: PlanStep[] | undefined
  for (const it of items) {
    const at = dbTimeMs(it.at)
    if (it.kind === 'tool') {
      const result = safeParse(it.result_json)
      if (isChecklist(it.tool)) {  // rendered as the checklist card, not an inline row
        const steps = (result as { steps?: PlanStep[] } | undefined)?.steps
        if (steps) plan = steps
        continue
      }
      const status: 'done' | 'error' = it.ok ? 'done' : 'error'
      const r = result as { url?: string; new_url?: string } | undefined
      const hasShot = it.has_screenshot === 1
      const hasVideo = it.has_video === 1
      messages.push({ id: nextId(), role: 'tool', content: '', refId: it.id, tool: it.tool,
        args: it.args_json || '', status, summary: it.summary || '', ms: it.ms || undefined,
        url: r?.url || r?.new_url, result, at, hasShot, hasVideo })
      activity.push({ id: it.id || nextId(), tool: it.tool || '', args: it.args_json || '',
        status, summary: it.summary || '', result, ms: it.ms || undefined, at, hasShot, hasVideo })
    } else if (it.kind === 'delegation') {
      // The timeline hands us the sub-agent itself — task, outcome, duration — instead of
      // the thousands of steps it took. Its steps load on demand, when the row is opened.
      const done = it.status === 'done' || it.status === 'error'
      const label = it.title || labelFromPrompt(it.task) || 'Sub-agent'
      const st = it.status === 'error' ? 'error'
        : it.status === 'stopped' ? 'stopped' : it.status === 'landing' ? 'landing'
        : done ? 'done' : 'running'
      messages.push({ id: nextId(), role: 'subagent', content: label,
        refId: it.id, ms: it.ms != null ? it.ms : undefined,
        status: st, summary: it.result || '', at, ...(it.node_id ? { nodeId: it.node_id } : {}),
        ...(it.branch ? { branch: it.branch } : {}), ...(it.playbook ? { playbook: it.playbook } : {}),
        ...(it.call_id ? { callId: it.call_id } : {}),
        ...reviewOf(it.review_json) })
      // Seed the clock for one still running, or when it finishes during THIS visit the
      // duration comes out empty — the number exists, and only a full reload would show it.
      if (st === 'running' && it.id) began[it.id] = at || Date.now()
    } else {
      const content = it.content || ''
      if (it.role === 'user' || it.role === 'assistant') {
        messages.push({ id: nextId(), role: it.role, content, reasoning: it.reasoning || undefined, at })
      } else if (it.role === 'thought') {
        messages.push({ id: nextId(), role: 'thought', content, reasoning: it.reasoning || undefined, at })
      } else if (it.role === 'learned') {
        messages.push({ id: nextId(), role: 'learned', content, at })
      } else if (it.role === 'summary') {
        messages.push({ id: nextId(), role: 'note', content: `📋 ${content}`, at })
      } else if (it.role === 'note') {
        messages.push({ id: nextId(), role: 'note', content, at,
                        ...(it.delegation_id ? { delegationId: it.delegation_id } : {}) })
      } else if (it.role === 'error') {
        // The run's own failure, as the live `run_error` drew it. Without this a run that never
        // reached its model read, once reopened, as one that finished and said nothing.
        messages.push({ id: nextId(), role: 'error', content, at })
      } else if (it.role === 'left_running') {
        let card: { processes?: LeftProcess[]; state?: LeftState; result?: LeftResult } = {}
        try { card = JSON.parse(content) } catch { /* an unreadable card shows nothing */ }
        if (card.processes?.length) {
          messages.push({ id: nextId(), role: 'left_running', content: '', refId: it.id,
            procs: card.processes, leftState: card.state || 'open',
            leftResult: card.result || undefined, at })
        }
      } else if (it.role === 'lead') {
        // The coordinator's word is persisted as its own role precisely so that a
        // night away leaves something to read. With no branch here it lived only in the open
        // socket — which is the state it was built to get out of.
        messages.push({ id: nextId(), role: 'lead', content, at })
      }
    }
  }
  return { messages, activity, plan, began }
}

// How far apart the server's stamp and this tab's may be for a live line and a recorded one to be
// the same line. The server stamps when the event was emitted, to the second; this tab when it
// applied it — a frame and a network hop later. A line said again minutes apart is two lines.
const SAME_LINE_MS = 30_000

// How far on a row is: running, then waiting to land, then over. A row without a status is over.
const progressOf = (st?: string) => (st === 'running' ? 0 : st === 'landing' ? 1 : 2)

/** Every field `live` has a value for — `undefined` is "not said", not "cleared". */
function said<T extends object>(live: T): Partial<T> {
  return Object.fromEntries(Object.entries(live).filter(([, v]) => v !== undefined)) as Partial<T>
}

/** One row the history and the live run both have: in the history's place, under the key it is
 *  already on screen with, as far on as either side knows it. The server's label and time stay. */
function sameRow(past: Message, live: Message): Message {
  if (progressOf(live.status) < progressOf(past.status)) return { ...past, id: live.id }
  return { ...past, ...said(live), id: live.id, content: past.content, at: past.at ?? live.at }
}

/** The history in front of the rows the socket delivered before it — each row once.
 *
 *  The live rows are the newest thing there is, so where they overlap the history they overlap its
 *  END: a run that flushed while the timeline was read, a session that ran in the background of an
 *  open tab. A tool row and a sub-agent carry the server's own id and are matched by it. A line
 *  (user, assistant, thought, note…) carries no id or seq from the socket, so it is matched by role
 *  and text, one to one — and only to a recorded line stamped within SAME_LINE_MS of it, or, with no
 *  stamp, only after the last row already matched: "continue" said an hour ago and "continue" said
 *  now are two rows. What matches nothing is live-only and follows the history, in arrival order. */
function mergeLive(s: Slice, past: History): Pick<Slice, 'messages' | 'activity' | 'plan' | 'subagentStart'> {
  const rows = past.messages.slice()
  const byRef = new Map<string, number>()
  rows.forEach((m, i) => { if (m.refId && (m.role === 'tool' || m.role === 'subagent')) byRef.set(`${m.role}:${m.refId}`, i) })
  const taken = new Set<number>()
  let after = -1  // the last history row a live one turned out to be
  const liveOnly: Message[] = []
  for (const m of s.messages) {
    let j = -1
    if ((m.role === 'tool' || m.role === 'subagent') && m.refId) {
      const k = byRef.get(`${m.role}:${m.refId}`)
      if (k !== undefined && !taken.has(k)) j = k
    } else {
      for (let k = m.at == null ? Math.max(after + 1, 0) : 0; k < rows.length; k++) {
        const c = rows[k]
        if (taken.has(k) || c.role !== m.role || c.content !== m.content) continue
        if (m.at == null ? after < 0 : (c.at == null || Math.abs(c.at - m.at) > SAME_LINE_MS)) continue
        j = k
        break
      }
    }
    if (j < 0) {
      liveOnly.push(m)
      continue
    }
    taken.add(j)
    after = Math.max(after, j)
    rows[j] = sameRow(rows[j], m)
  }
  // The rail: the history's steps, then the live ones it does not have (a sub-agent's among them).
  const live = new Map(s.activity.map((r) => [r.id, r]))
  const activity = past.activity.map((r) => {
    const l = live.get(r.id)
    return l && progressOf(l.status) >= progressOf(r.status) ? { ...r, ...said(l) } : r
  })
  const known = new Set(past.activity.map((r) => r.id))
  activity.push(...s.activity.filter((r) => !known.has(r.id)))
  return {
    messages: [...rows, ...liveOnly],
    activity,
    // A checklist the live run has already sent is newer than any the history ends on.
    plan: s.plan.length > 0 ? s.plan : (past.plan ?? s.plan),
    subagentStart: { ...past.began, ...(s.subagentStart || {}) },
  }
}

type Stamped = ServerEvent & Stamp & { session_id?: string }

/** Already in this slice: the same server process said it, and this tab is past it. */
export function alreadyApplied(s: Slice, e: Stamped): boolean {
  return e.seq != null && e.epoch != null && s.epoch === e.epoch && (s.lastSeq ?? 0) >= e.seq
}

const isToken = (e: { type: string }) => e.type === 'assistant_token' || e.type === 'reasoning_token'
// The voice glyph/live.py `_voice` folds by: delegation and actor, each '' when absent.
const foldKey = (e: any) => `${e.type}|${e.delegation_id || ''}|${e.actor || ''}`

function nextFoldRun(s: Slice, e: Stamped): Slice['foldRun'] {
  if (!isToken(e) || e.seq == null) return null
  const key = foldKey(e)
  const prev = s.foldRun
  const carried = prev && prev.key === key && prev.seq === (e.seq_first ?? e.seq) - 1 ? prev.chars : 0
  return { key, seq: e.seq, chars: carried + ((e as { delta?: string }).delta ?? '').length }
}

/** reduceSlice, once per event, keeping the stamp. */
export function applyStamped(s: Slice, e: Stamped): Slice {
  if (alreadyApplied(s, e)) return s
  const next = reduceSlice(s, e)
  return e.seq != null && e.epoch != null
    ? { ...next, epoch: e.epoch, lastSeq: e.seq, foldRun: nextFoldRun(s, e) }
    : next
}

// Everything a run in flight puts on screen that is not a row. A rebuild starts these empty and
// lets the tail say them again.
const IN_FLIGHT_CLEARED: Partial<Slice> = {
  draft: '', reasoningDraft: '', subagentDraft: {}, subagentReasoning: {}, subagentNow: {},
  streamingWrites: [], subagentStreamingWrites: {}, subagentRecentWrites: {}, streamFileIx: {},
  currentActivity: null, cockpitLog: [], files: [], fileIx: {}, streamBuffer: '', loopProgress: null,
}

// What only this screen holds: a note it added itself (a stop, a context compression), the person's
// own message before the server wrote it. A rebuild replaced `messages` with the timeline and lost
// them (final review I3). Not the truncation note: each rebuild says that afresh.
const TRUNCATED_NOTE = 'Earlier steps of this run are not shown yet — they appear once the run writes them.'
const isLocalRow = (m: Message) => (m.role === 'note' || m.role === 'user') && !m.refId && m.content !== TRUNCATED_NOTE
// A spend, not a state: a tab that already counted it keeps its total through a rebuild, so
// applying it again from the tail doubled the meter.
const isCumulative = (e: { type: string }) => e.type === 'token_usage' || e.type === 'behaviour_spoke'

/** The session as the server has it now, from what this tab already holds.
 *
 *  It carries on where it is when it provably saw everything the server has not written: the same
 *  process and nothing written past what it saw. A folded tail entry that started before its last
 *  event and grew after it is cut by what the tab applied of it (`foldRun`); clicking back to a
 *  streaming session always lands mid-fold, and rebuilding there wiped the cockpit and doubled the
 *  meters (final review I3). Otherwise it is rebuilt from the timeline plus the tail, which between
 *  them hold every event once (backend: read under the flush's lock). Then the socket events held
 *  during the read, each once. */
export function applyJoin(s: Slice, j: JoinSnapshot): Slice {
  const { live } = j
  const seen = s.lastSeq ?? 0
  const sameRun = s.loaded && s.epoch === live.epoch
  const straddler = live.tail.find((e) => (e.seq_first ?? e.seq ?? 0) <= seen && (e.seq ?? 0) > seen)
  const fold = s.foldRun
  // A token entry is cut by what this tab applied of it; progress (and reset tool_call_delta)
  // replace whole, so they apply without character slicing.
  const cuttable = !straddler || straddler.type === 'tool_call_progress'
    || (straddler.type === 'tool_call_delta' && !!(straddler as { reset?: boolean }).reset)
    || (isToken(straddler) && !!fold && fold.seq === seen && fold.key === foldKey(straddler))
  const carryOn = sameRun && seen >= live.persisted_upto && cuttable
  let out: Slice
  let timelineRows = 0
  if (carryOn) {
    out = s
    for (const e of live.tail) {
      if ((e.seq ?? 0) <= seen) continue
      if (e === straddler && isToken(e) && fold) {
        const rest = { ...e, delta: (e as { delta: string }).delta.slice(fold.chars) } as Stamped
        out = { ...reduceSlice(out, rest), epoch: live.epoch, lastSeq: e.seq,
                foldRun: { key: fold.key, seq: e.seq ?? 0, chars: (e as { delta: string }).delta.length } }
      } else {
        out = applyStamped(out, e)
      }
    }
  } else {
    const past = historyFromTimeline(j.timeline)
    timelineRows = past.messages.length
    out = { ...s, ...IN_FLIGHT_CLEARED, messages: past.messages, activity: past.activity,
            plan: past.plan ?? [], subagentStart: past.began, loaded: true, epoch: live.epoch, lastSeq: 0,
            foldRun: null,
            // Not carried over: a run that ended while this tab was away left no run_finished here,
            // and only the server's answer (plus a run_started in the tail) may say it is running.
            running: live.running,
            ...(live.running ? {} : { workingSince: 0, currentTask: '', operating: '' }) }
    for (const e of live.tail) {
      if (s.epoch === live.epoch && isCumulative(e) && (e.seq ?? 0) <= seen) continue
      const plan = out.plan
      out = applyStamped(out, e)
      // The tail keeps the run's start through every flush (glyph/live.py `_STATE`), and a start
      // clears the checklist. One behind the written line came before every step the timeline
      // holds, so the timeline's checklist is newer than it.
      // Its replay also restarted the elapsed timers at the join's own time on every click-back
      // (residual R3); a tab that saw this very start keeps the time it saw it at.
      if (e.type === 'run_started' && (e.seq ?? 0) <= live.persisted_upto) {
        const sawIt = s.epoch === live.epoch && !!s.runStartedAt && (e.seq ?? 0) <= seen
        out = { ...out, plan, ...(sawIt ? { runStartedAt: s.runStartedAt } : {}) }
      }
    }
  }
  // The read describes the instant `live.seq`: anything stamped up to it is in the timeline or the
  // tail, so a held event at or before it is already here.
  out = { ...out, epoch: live.epoch, lastSeq: Math.max(out.lastSeq ?? 0, live.seq) }
  for (const e of s.joinBuffer ?? []) out = applyStamped(out, e)
  if (live.truncated && !carryOn) {
    out = { ...out, messages: [...out.messages, { id: nextId(), role: 'note', at: Date.now(), content: TRUNCATED_NOTE }] }
  }
  if (!carryOn) {
    // Each local row once: one the rebuilt rows already say (the timeline, the tail) is not
    // carried, matched by role and content as many times as it occurs.
    const have = new Map<string, number>()
    const k = (m: Message) => `${m.role}\u0000${m.content}`
    for (const m of out.messages) have.set(k(m), (have.get(k(m)) ?? 0) + 1)
    const mine = s.messages.filter((m) => {
      if (!isLocalRow(m)) return false
      const n = have.get(k(m)) ?? 0
      if (n > 0) { have.set(k(m), n - 1); return false }
      return true
    })
    if (mine.length) {
      out = { ...out, messages: [...out.messages.slice(0, timelineRows), ...mine,
                                 ...out.messages.slice(timelineRows)] }
    }
  }
  return { ...out, joinBuffer: null, running: out.running }
}

export const useSessionState = create<State>((set, get) => {
  // Every write that is NOT a server event — a message the person sent, a note, a truncation, a
  // history read — goes through here, and first hands on whatever socket events are still waiting
  // for their animation frame (lib/frameBatch). Those arrived earlier; applied after, a Send made in
  // that gap put the person's message above a tool row the server had sent before it, and the
  // transcript read differently from the database until a reload (A3 final review I2).
  const update = (id: string, fn: (s: Slice) => Slice) => {
    flushAllBatchers()
    set((st) => ({ slices: { ...st.slices, [id]: fn(st.slices[id] ?? EMPTY_SLICE) } }))
  }

  return {
    slices: {},
    get: (id) => get().slices[id] ?? EMPTY_SLICE,

    ensureHistory: (id, rows) =>
      update(id, (s) => {
        if (s.loaded || s.messages.length > 0) return { ...s, loaded: true }
        const messages = rows
          .filter((r) => ['user', 'assistant', 'summary'].includes(r.role))
          .map((r) => {
            const at = dbTimeMs(r.created_at)
            return r.role === 'summary'
              ? { id: nextId(), role: 'note' as const, content: `📋 ${r.content}`, at }
              : { id: nextId(), role: r.role as 'user' | 'assistant', content: r.content, at }
          })
        return { ...s, messages, loaded: true }
      }),

    // Rebuild the FULL rich view from the persisted timeline (tool calls + results, thoughts,
    // reasoning, notices, plan) — so reopening a session after a reload looks like it did live.
    // Once loaded, never again: what is in memory then is the whole story. Before that, a slice can
    // already hold rows — a session running right now gets its socket events before the timeline
    // answers — and those are the NEWEST rows, not the history: the history goes in front of them
    // (mergeLive). Refusing to touch a populated slice showed a reopened running session as its
    // last five live rows while the server held twenty.
    // `update` hands on the frame batcher's queued events first, so an event that arrived before
    // this answer is a live row here, never one applied after the merge and landing above it.
    rehydrate: (id, items) =>
      update(id, (s) => {
        if (s.loaded) return s
        const past = historyFromTimeline(items)
        if (s.messages.length > 0 || s.activity.length > 0) return { ...s, ...mergeLive(s, past), loaded: true }
        return { ...s, messages: past.messages, activity: past.activity, plan: past.plan ?? s.plan, loaded: true,
                 subagentStart: past.began, currentActivity: null, cockpitLog: [], files: [], fileIx: {}, streamFileIx: {},
                 streamingWrites: [], subagentStreamingWrites: {}, subagentRecentWrites: {}, streamBuffer: '' }
      }),

    beginJoin: (id) => update(id, (s) => (s.joinBuffer ? s : { ...s, joinBuffer: [] })),
    join: (id, j) => update(id, (s) => applyJoin(s, j)),
    cancelJoin: (id) => update(id, (s) => {
      let out: Slice = { ...s, joinBuffer: null }
      for (const e of s.joinBuffer ?? []) out = applyStamped(out, e)
      return out
    }),

    markRunningIf: (id, running) => update(id, (s) => ({ ...s, running })),
    setOperating: (id, app) => update(id, (s) => (s.operating === app ? s : { ...s, operating: app })),

    addUserMessage: (id, text, attachments) =>
      update(id, (s) => ({ ...s, messages: [...s.messages, { id: nextId(), role: 'user', content: text, at: Date.now(), ...(attachments && attachments.length ? { attachments } : {}) }] })),

    addNote: (id, text) =>
      update(id, (s) => ({ ...s, messages: [...s.messages, { id: nextId(), role: 'note', content: text, at: Date.now() }] })),

    truncateFrom: (id, messageId) =>
      update(id, (s) => {
        const idx = s.messages.findIndex((m) => m.id === messageId)
        return idx === -1 ? s : { ...s, messages: s.messages.slice(0, idx), draft: '' }
      }),

    handleEvent: (e) => get().handleEvents([e]),

    // A whole frame's events in ONE set (lib/frameBatch.ts feeds this from the socket): one store
    // notification, one render, however many tokens arrived. In order, each through the same
    // reducer as a single event — every slice they touch is written, as `update` writes it.
    handleEvents: (events) => {
      if (!events.some((e) => e.session_id)) return
      set((st) => {
        const slices = { ...st.slices }
        for (const e of events) {
          const id = e.session_id
          if (!id) continue
          const prev = slices[id] ?? EMPTY_SLICE
          try {
            slices[id] = prev.joinBuffer
              ? { ...prev, joinBuffer: [...prev.joinBuffer, e as Stamped] }   // held until the read lands
              : applyStamped(prev, e as Stamped)
          } catch (err) {
            // One malformed event is dropped, not the frame it arrived in (the socket used to
            // swallow a throw per message — lib/ws.ts).
            slices[id] = prev
            console.error('sessionState: event not applied', e.type, err)
          }
        }
        return { slices }
      })
    },
  }
})
