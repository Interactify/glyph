import { useEffect, useState, type CSSProperties } from 'react'
import { useSettings } from '../store/settings'
import { useModelStatus } from '../store/modelStatus'
import { useProjects } from '../store/projects'
import { useSessions } from '../store/sessions'
import { useLlmQueue } from '../store/llmQueue'
import { useRouterStatus } from '../store/routerStatus'
import type { Message } from '../store/sessionState'
import { MODEL_FIELDS, serverRows, splitRef } from '../lib/modelServers'
import type { LlmSettings, ModelServer, RouterStatus, ServerSpeed } from '../lib/api'
import { openCommandPalette } from './CommandPalette'
import { paletteChord } from '../lib/platform'
import { RailToggle } from './RailToggle'
import { RouterNodesPanel } from './RouterNodesPanel'
import { Icon } from './Icon'

// The shell's top bar (spec §1.4): the wordmark, where you are, one pill per model server, ⌘K, and
// the activity rail's toggle (the rail is hidden until asked for — store/rail.ts).
// A pill claims only what the app knows. The pulse means "reachable", and only the primary has a
// signal for that (the model-status check); every other server gets no dot rather than a guessed
// one. Every pill meters the model calls running on its server right now — every session's, the
// verifier's, a sub-agent's — against that server's `parallel`, from the backend's own in-flight
// registry (agent/llm.py `_llm_calls`, pushed as `llm_queue`). It used to count only the open
// session's sub-agents on the execution server, which are rare: the bar read 0/4 while the model
// was working, and every other server showed its capacity with no count at all (26/9).
// Beside the slots, how fast that server's model WRITES (agent/llm.py `llm_speed`): tokens per second
// after the first token, so a long prompt being read does not pass for a slow model. Only measured
// calls count, and a server with none shows no speed at all rather than a guessed one.

/** What each role field is called on a pill; the main model needs no label. */
const ROLE_LABEL: Record<(typeof MODEL_FIELDS)[number], string> = {
  model: '',
  utility_model: 'utility',
  execution_model: 'exec',
  decomposition_model: 'plan',
  verification_model: 'verify',
  escalation_model: 'escalate',
}

/** Which server a role field's reference points at: an unqualified model (or an empty role, which
 *  inherits the main model) lives on the primary. */
function serverOf(ref: string, settings: LlmSettings, primaryId: string): string {
  const [server] = splitRef(ref)
  if (server) return server
  if (ref) return primaryId
  const [mainServer] = splitRef(settings.model || '')
  return mainServer ?? primaryId
}

/** The first role that runs on this server, as `[model, role label]`. */
function roleOn(serverId: string, settings: LlmSettings, primaryId: string): [string, string] | null {
  const rec = settings as unknown as Record<string, string | undefined>
  for (const f of MODEL_FIELDS) {
    const ref = rec[f] || ''
    if (!ref) continue
    if (serverOf(ref, settings, primaryId) === serverId) return [splitRef(ref)[1], ROLE_LABEL[f]]
  }
  return null
}

export function Wordmark() {
  const sq = (x: number, y: number, fill: string) => (
    <rect x={x} y={y} width={2} height={2} style={{ fill }} />
  )
  return (
    <span className="flex items-center gap-2.5 shrink-0">
      <svg width="18" height="18" viewBox="0 0 6 6" aria-hidden="true" shapeRendering="crispEdges">
        {sq(0, 0, 'var(--accent)')}
        {sq(4, 0, 'var(--purple)')}
        {sq(2, 2, 'var(--accent-2)')}
        {sq(0, 4, 'var(--purple)')}
        {sq(4, 4, 'var(--accent)')}
      </svg>
      <span className="font-bold tracking-[3px] text-[var(--text)]">GLYPH</span>
    </span>
  )
}

function SlotMeter({ n, p, waiting, video }: { n: number; p: number; waiting: number; video: number }) {
  const over = n > p
  return (
    <span data-testid="slot-meter" className="flex items-center gap-1.5 ml-1">
      <span className="flex gap-[2px]" aria-hidden="true">
        {Array.from({ length: p }, (_, i) => (
          <span
            key={i}
            data-testid="slot-cell"
            data-on={String(i < n)}
            className={`block w-[6px] h-[10px] ${i < n ? (over ? 'bg-[var(--warn)]' : 'bg-[var(--accent)]') : 'bg-[var(--border)]'}`}
          />
        ))}
      </span>
      <span className={`sys ${over ? 'text-[var(--warn)]' : 'text-[var(--faint)]'}`}>{`${n}/${p}`}</span>
      {waiting > 0 && <span className="sys text-[var(--warn)]">{`+${waiting} waiting`}</span>}
      {video > 0 && <span className="sys text-[var(--warn)]">{`+${video} waiting for a render`}</span>}
    </span>
  )
}

/** "38" for a usable speed, "4.6" for a slow one, where the decimal is the difference. */
function rate(tokS: number): string {
  return tokS >= 10 ? String(Math.round(tokS)) : tokS.toFixed(1)
}

/** What the pill says: the server's total while several streams share it, else one stream's speed —
 *  and when several shared it but nothing was written in the last minute, that it is per stream. */
export function speedLabel(sp: ServerSpeed): string {
  const streams = sp.streams ?? 1
  if (sp.live && sp.total_tok_s != null) {
    return streams > 1
      ? `${rate(sp.total_tok_s)} tok/s (${streams}×${rate(sp.tok_s ?? sp.total_tok_s / streams)})`
      : `${rate(sp.total_tok_s)} tok/s`
  }
  if (streams > 1) {
    return sp.total_tok_s != null
      ? `${rate(sp.total_tok_s)} tok/s (${streams}×${rate(sp.tok_s ?? sp.total_tok_s / streams)})`
      : `${rate(sp.tok_s ?? 0)} tok/s per stream`
  }
  return `${rate(sp.tok_s ?? 0)} tok/s`
}

/** "5 s", "2 min", "3 h": how long ago an epoch-seconds time was. */
function ago(at: number, nowMs: number): string {
  const s = Math.max(0, Math.round(nowMs / 1000 - at))
  if (s < 60) return `${s} s`
  if (s < 3600) return `${Math.floor(s / 60)} min`
  return `${Math.floor(s / 3600)} h`
}

/** The hover detail: what was measured, over how many calls, on which model, and how long ago. The
 *  first token is named as such, not as "reading the prompt": its wait also holds a model load, a
 *  retry, or reasoning a server does not stream. */
export function speedDetail(sp: ServerSpeed, nowMs: number = Date.now()): string {
  const n = sp.samples
  const calls = n === 1 ? 'last measured call' : `last ${n} measured calls`
  const streams = sp.streams ?? 1
  // One stream's speed is not the server's: four at 17 tok/s are ~68 tok/s of writing (9/10).
  const parts = sp.live && sp.total_tok_s != null
    ? (streams > 1
        ? [`Writing speed ${rate(sp.total_tok_s)} tok/s in total now`,
           `${rate(sp.tok_s ?? 0)} tok/s per stream across ${streams} active streams`]
        : [`Writing speed ${rate(sp.total_tok_s)} tok/s now`])
    : streams > 1
      ? [...(sp.total_tok_s != null ? [`Writing speed ${rate(sp.total_tok_s)} tok/s in total over the last minute`] : []),
         `${rate(sp.tok_s ?? 0)} tok/s per stream with ${streams} at once (${calls})`]
      : [`Writing speed ${rate(sp.tok_s ?? 0)} tok/s (${calls})`]
  if (sp.ttft_ms != null) {
    const first = sp.ttft_ms < 1000 ? `${sp.ttft_ms} ms` : `${(sp.ttft_ms / 1000).toFixed(1)} s`
    parts.push(`first token after ${first}${n === 1 ? '' : ' on average'}`)
  }
  if (sp.model) parts.push(sp.model)
  if (!sp.live && sp.at != null) parts.push(`updated ${ago(sp.at, nowMs)} ago`)
  return parts.join(' · ')
}

function modelParallelFor(server: ModelServer, modelId: string): number {
  const mp = server.model_parallel
  if (mp && modelId) {
    const want = modelId.toLowerCase()
    for (const [k, v] of Object.entries(mp)) {
      if (k.toLowerCase() === want && typeof v === 'number' && v > 0) return Math.max(1, v)
    }
  }
  return Math.max(1, server.parallel || 1)
}

function effectiveServerSlots(server: ModelServer, routerStatus?: RouterStatus): number {
  const base = Math.max(1, server.parallel || 1)
  if (!routerStatus?.supported) return base
  const nodeCount = Object.keys(routerStatus.nodes).length
  if (nodeCount < 2) return base
  const active = routerStatus.models.filter((m) => (m.state === 'ready' || m.state === 'loading') && m.nodes.length > 0)
  if (active.length === 0) return base
  // Sum slot budgets across models loaded on disjoint partial-cluster nodes; if only one model is
  // loaded, use its per-model override when set.
  if (active.length === 1) return modelParallelFor(server, active[0].id)
  const usedNodes = new Set<string>()
  let total = 0
  let disjoint = true
  for (const m of active) {
    if (m.nodes.some((n) => usedNodes.has(n))) {
      disjoint = false
      break
    }
    for (const n of m.nodes) usedNodes.add(n)
    total += modelParallelFor(server, m.id)
  }
  return disjoint && total > 0 ? total : base
}

function ServerPill({ server, primary, model, role, dot, live, waiting, video, speed, routerStatus, modelLoad, open, onToggleRouter }: {
  server: ModelServer
  primary: boolean
  model: string
  role: string
  /** 'reachable' | 'unreachable' for the primary while the backend is up; null = no signal. */
  dot: 'reachable' | 'unreachable' | null
  /** Model calls running on this server now, and those waiting for a slot. */
  live: number
  waiting: number
  /** Calls Glyph holds back while an image or a video renders here — a free slot would not start them. */
  video: number
  /** This server's measured writing speed; undefined = nothing measured there yet. */
  speed?: ServerSpeed
  /** Slipstream router status when this server supports /router/status. */
  routerStatus?: RouterStatus
  /** Per-model live call counts (`modelLower -> [running, queued]`) for Slipstream detail. */
  modelLoad?: Record<string, [number, number]>
  open?: boolean
  onToggleRouter?: () => void
}) {
  const p = effectiveServerSlots(server, routerStatus)
  const sp = speed && speed.tok_s != null && (speed.samples > 0 || speed.live) ? speed : null
  const detail = sp ? speedDetail(sp) : ''
  const hasRouter = Boolean(routerStatus?.supported)
  const activeModels = hasRouter
    ? routerStatus!.models.filter((m) => m.state === 'ready' || m.state === 'loading')
    : []
  const routerSummary = hasRouter && activeModels.length > 0
    ? activeModels.map((m) => {
        const slots = modelParallelFor(server, m.id)
        const mRunning = modelLoad?.[m.id.toLowerCase()]?.[0] ?? 0
        const mSp = speed?.models
          ? Object.entries(speed.models).find(([k]) => k.toLowerCase() === m.id.toLowerCase())?.[1]
          : undefined
        const mRate = mSp
          ? (mSp.live && mSp.total_tok_s != null
              ? ` · ${rate(mSp.total_tok_s)} tok/s`
              : mSp.tok_s != null
                ? ` · ${rate((mSp.streams ?? 1) > 1 && mSp.total_tok_s != null ? mSp.total_tok_s : mSp.tok_s)} tok/s`
                : '')
          : ''
        return `${m.id}${m.nodes.length ? ` (${m.nodes.join('+')})` : ''} ${mRunning}/${slots}${mRate}`
      }).join(', ')
    : ''
  const title = [
    `${server.name}${primary ? ' (primary)' : ''}${server.base_url ? ` — ${server.base_url}` : ''}`,
    dot === 'reachable' ? 'reachable' : dot === 'unreachable' ? 'not reachable, or no model ready' : '',
    routerSummary ? `Loaded: ${routerSummary}` : '',
    `${live} of ${p} parallel slot${p === 1 ? '' : 's'} in use now`
      + (waiting ? `, ${waiting} call${waiting === 1 ? '' : 's'} waiting for one` : '')
      + (video ? `, ${video} call${video === 1 ? '' : 's'} waiting for a render` : ''),
    detail,
    hasRouter ? 'Click to manage router nodes & models' : '',
  ].filter(Boolean).join(' · ')
  const inner = (
    <>
      {dot && (
        <>
          <span
            data-testid="server-dot"
            data-state={dot}
            aria-hidden="true"
            className={`block w-[7px] h-[7px] shrink-0 ${dot === 'reachable' ? 'g-pulse bg-[var(--success)]' : 'bg-[var(--danger)]'}`}
            style={{ '--g-pulse-color': 'var(--success)' } as CSSProperties}
          />
          {/* The dot says it in colour; this says it in words, for a screen reader. */}
          <span className="sr-only">{dot === 'reachable' ? 'reachable' : 'not reachable'}</span>
        </>
      )}
      <span className="text-[var(--muted)]">{server.name}</span>
      {model && (
        <>
          <span className="text-[var(--faint)]">·</span>
          <span className="text-[var(--text)] truncate max-w-[14rem]">{model}</span>
        </>
      )}
      {role && <span className="text-[var(--faint)]">{role}</span>}
      {hasRouter && Object.keys(routerStatus!.nodes).length > 0 && (
        <span className="text-[10px] text-[var(--accent)]" data-testid="router-node-count">
          {activeModels.length}/{Object.keys(routerStatus!.nodes).length}n
        </span>
      )}
      <SlotMeter n={live} p={p} waiting={waiting} video={video} />
      {sp && (
        <>
          <span className="text-[var(--faint)]">·</span>
          <span data-testid="server-speed" title={detail} className="sys text-[var(--faint)]">
            {speedLabel(sp)}
          </span>
        </>
      )}
      {hasRouter && <span aria-hidden="true" className="text-[var(--faint)] ml-0.5">▾</span>}
    </>
  )
  if (hasRouter && onToggleRouter) {
    return (
      <button
        type="button"
        data-testid={`server-pill-${server.name}`}
        aria-expanded={open}
        aria-haspopup="dialog"
        title={title}
        onClick={onToggleRouter}
        className={`g-press flex items-center gap-2 border px-2.5 py-[5px] text-[12px] whitespace-nowrap min-w-0 hover:border-[var(--accent)] ${
          open ? 'border-[var(--accent)] bg-[var(--panel)]' : 'border-[var(--border)]'
        }`}
      >
        {inner}
      </button>
    )
  }
  return (
    <span
      data-testid={`server-pill-${server.name}`}
      title={title}
      className="flex items-center gap-2 border border-[var(--border)] px-2.5 py-[5px] text-[12px] whitespace-nowrap min-w-0"
    >
      {inner}
    </span>
  )
}

const subagentCounts = new WeakMap<Message[], number>()
/** How many sub-agents are working, memoised on the array: it only changes when a row does. */
export function runningSubagents(messages: Message[] | undefined): number {
  if (!messages) return 0
  let n = subagentCounts.get(messages)
  if (n === undefined) {
    n = messages.reduce((c, m) => c + (m.role === 'subagent' && m.status === 'running' ? 1 : 0), 0)
    subagentCounts.set(messages, n)
  }
  return n
}

function isLocalBrowser(): boolean {
  try {
    const conn = (window as unknown as { glyphDesktop?: { connection?: { mode?: string } } }).glyphDesktop?.connection
    if (conn?.mode === 'remote') return false
    const h = window.location.hostname
    return h === 'localhost' || h === '127.0.0.1' || h === '::1' || h === '[::1]'
  } catch {
    return false
  }
}

export function TopBar({
  sessionId,
  connected,
  onQuit,
}: {
  sessionId: string | null
  connected: boolean
  onQuit?: () => void
}) {
  const settings = useSettings((s) => s.settings)
  const ready = useModelStatus((s) => s.status.ready)
  const project = useProjects((s) => s.projects.find((p) => p.id === s.selectedId))
  const session = useSessions((s) => (sessionId ? s.sessions.find((x) => x.id === sessionId) : undefined))
  const calls = useLlmQueue((s) => s.calls)
  const speed = useLlmQueue((s) => s.speed)
  const routerByServer = useRouterStatus((s) => s.byServer)
  const [openRouterId, setOpenRouterId] = useState<string | null>(null)

  const servers = serverRows(settings)
  const serverIdsKey = servers.map((s) => s.id).join(',')

  useEffect(() => {
    if (!connected || !serverIdsKey) return
    void useRouterStatus.getState().fetchAll(serverIdsKey.split(','))
  }, [connected, serverIdsKey])

  useEffect(() => {
    if (!openRouterId) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpenRouterId(null) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [openRouterId])

  const openServer = openRouterId ? servers.find((s) => s.id === openRouterId) : undefined
  const primaryId = servers[0].id
  // A call made before servers had ids carries none: it waits on the primary.
  // [running, queued for a slot, held back while an image or a video renders] — QueuePanel names the third
  // apart too; counted as queued, it read as a slot shortage.
  const load: Record<string, [number, number, number]> = {}
  const modelLoadByServer: Record<string, Record<string, [number, number]>> = {}
  for (const c of calls) {
    const sid = c.server || primaryId
    const n = (load[sid] ??= [0, 0, 0])
    n[c.state === 'running' ? 0 : c.state === 'waiting_media' ? 2 : 1] += 1
    const mk = (c.model || '').toLowerCase()
    if (mk) {
      const sm = (modelLoadByServer[sid] ??= {})
      const mn = (sm[mk] ??= [0, 0])
      mn[c.state === 'running' ? 0 : 1] += 1
    }
  }
  const chord = paletteChord()

  return (
    <header
      className="g-boot hidden md:flex relative h-11 shrink-0 items-center gap-4 px-4 border-b border-[var(--border)] bg-[color-mix(in_srgb,var(--sidebar)_92%,transparent)] text-[13px] text-[var(--text)]"
    >
      <Wordmark />
      <nav aria-label="Where you are" className="flex items-center gap-4 min-w-0">
        {project && (
          <>
            <span className="text-[var(--faint)]" aria-hidden="true">/</span>
            <span className="truncate">{project.name}</span>
          </>
        )}
        {project && session && (
          <>
            <span className="text-[var(--faint)]" aria-hidden="true">/</span>
            <span className="truncate text-[var(--muted)]">{session.title}</span>
          </>
        )}
      </nav>
      <span className="flex-1" />
      <div className="flex items-center gap-2 min-w-0 overflow-hidden">
        {servers.map((srv, i) => {
          const primary = i === 0
          const on = roleOn(srv.id, settings, primaryId)
          const rStatus = routerByServer[srv.id]
          return (
            <ServerPill
              key={srv.id}
              server={srv}
              primary={primary}
              model={on?.[0] ?? ''}
              role={on?.[1] ?? ''}
              dot={primary && connected ? (ready ? 'reachable' : 'unreachable') : null}
              live={load[srv.id]?.[0] ?? 0}
              waiting={load[srv.id]?.[1] ?? 0}
              video={load[srv.id]?.[2] ?? 0}
              speed={speed?.[srv.id]}
              routerStatus={rStatus}
              modelLoad={modelLoadByServer[srv.id]}
              open={openRouterId === srv.id}
              onToggleRouter={() => {
                const next = openRouterId === srv.id ? null : srv.id
                setOpenRouterId(next)
                if (next) void useRouterStatus.getState().fetch(next, true)
              }}
            />
          )
        })}
      </div>
      {openServer && routerByServer[openServer.id]?.supported && (
        <>
          <div
            data-testid="router-popover-scrim"
            className="fixed inset-0 z-40"
            onClick={() => setOpenRouterId(null)}
          />
          <div
            data-testid="router-popover"
            role="dialog"
            aria-label={`${openServer.name} router nodes`}
            className="absolute right-4 top-full z-50 mt-1 w-[26rem] max-w-[92vw] max-h-[75vh] overflow-y-auto border border-[var(--border)] bg-[var(--panel)] p-3 shadow-lg"
          >
            <RouterNodesPanel serverId={openServer.id} serverName={openServer.name} compact />
          </div>
        </>
      )}
      <button
        type="button"
        onClick={openCommandPalette}
        aria-label="Open the command palette"
        title={`Go anywhere in Glyph (${chord})`}
        className="g-press shrink-0 text-[12px] text-[var(--text)] bg-[var(--panel)] border border-[var(--border-soft)] px-2.5 py-[5px] hover:bg-[var(--accent)] hover:text-[var(--on-accent)]"
      >
        {chord}
      </button>
      <RailToggle />
      {onQuit && connected && isLocalBrowser() && (
        <button
          type="button"
          onClick={onQuit}
          aria-label="Quit Glyph"
          title="Quit Glyph (stops the local server)"
          className="g-press shrink-0 flex items-center gap-1.5 text-[12px] text-[var(--muted)] bg-[var(--panel)] border border-[var(--border-soft)] px-2 py-[5px] hover:border-[var(--danger)] hover:text-[var(--danger)]"
        >
          <Icon name="power" size={13} />
          <span className="hidden lg:inline">Quit</span>
        </button>
      )}
    </header>
  )
}
