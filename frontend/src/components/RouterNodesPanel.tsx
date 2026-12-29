import { useState } from 'react'
import { useRouterStatus } from '../store/routerStatus'
import { useSettings } from '../store/settings'
import { useLlmQueue } from '../store/llmQueue'
import { useChatModels } from '../lib/sessionModel'
import { serverRows } from '../lib/modelServers'
import type { ModelServer, ModelSpeed, RouterModel } from '../lib/api'

const SLOT_CHOICES = [1, 2, 3, 4, 6, 8, 12, 16] as const

function lookupModelParallel(server: ModelServer | undefined, modelId: string): number | null {
  const mp = server?.model_parallel
  if (!mp || !modelId) return null
  const want = modelId.toLowerCase()
  for (const [k, v] of Object.entries(mp)) {
    if (k.toLowerCase() === want && typeof v === 'number' && v > 0) return v
  }
  return null
}

function lookupModelSpeed(models: Record<string, ModelSpeed> | undefined, modelId: string): ModelSpeed | null {
  if (!models || !modelId) return null
  const want = modelId.toLowerCase()
  for (const [k, v] of Object.entries(models)) {
    if (k.toLowerCase() === want) return v
  }
  return null
}

function fmtTokS(sp: ModelSpeed | null): string {
  if (!sp) return ''
  const v = sp.live && sp.total_tok_s != null
    ? sp.total_tok_s
    : (sp.streams ?? 1) > 1 && sp.total_tok_s != null
      ? sp.total_tok_s
      : sp.tok_s
  if (v == null || v <= 0) return ''
  return `${v >= 10 ? Math.round(v) : v.toFixed(1)} tok/s`
}

const STATE_DOT: Record<string, string> = {
  ready: 'bg-[var(--success)]',
  loading: 'bg-[var(--warn)]',
  failed: 'bg-[var(--danger)]',
  stopped: 'bg-[var(--faint)]',
  stopping: 'bg-[var(--warn)]',
}

function fmtGb(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return ''
  return `${v >= 10 ? Math.round(v) : Number(v.toFixed(1))} GB`
}

function sameNodeSet(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false
  const s = new Set(a)
  return b.every((x) => s.has(x))
}

function placementLabel(nodes: string[]): string {
  return nodes.join(' + ')
}

function isModelActiveOn(m: RouterModel, nodes: string[]): boolean {
  return (m.state === 'ready' || m.state === 'loading') && m.nodes.length > 0 && sameNodeSet(m.nodes, nodes)
}

/**
 * Generic Slipstream router node/placement control panel.
 * Reads all node names, memory capacities, and valid model placements dynamically from
 * GET /router/status — zero hardcoded node names.
 */
export function RouterNodesPanel({
  serverId,
  serverName,
  compact = false,
}: {
  serverId: string
  serverName?: string
  compact?: boolean
}) {
  const status = useRouterStatus((s) => s.byServer[serverId])
  const loading = useRouterStatus((s) => Boolean(s.loading[serverId]))
  const busy = useRouterStatus((s) => s.busy)
  const error = useRouterStatus((s) => s.error[serverId] || '')
  const fetchStatus = useRouterStatus((s) => s.fetch)
  const loadModel = useRouterStatus((s) => s.loadModel)
  const unloadModel = useRouterStatus((s) => s.unloadModel)
  const settings = useSettings((s) => s.settings)
  const setModelParallel = useSettings((s) => s.setModelParallel)
  const calls = useLlmQueue((s) => s.calls)
  const serverSpeed = useLlmQueue((s) => s.speed?.[serverId])
  const [savingSlots, setSavingSlots] = useState<Record<string, boolean>>({})

  if (!status?.supported) return null

  const servers = serverRows(settings)
  const server = servers.find((s) => s.id === serverId)
  const defaultParallel = Math.max(1, server?.parallel || 1)
  const primaryId = servers[0]?.id ?? 'primary'

  const liveByModel: Record<string, { running: number; queued: number }> = {}
  for (const c of calls) {
    if ((c.server || primaryId) !== serverId) continue
    const key = (c.model || '').toLowerCase()
    const cur = (liveByModel[key] ??= { running: 0, queued: 0 })
    if (c.state === 'running') cur.running += 1
    else cur.queued += 1
  }

  const handleSlotsChange = async (modelId: string, raw: string) => {
    const val = raw === '' ? null : Number(raw)
    setSavingSlots((prev) => ({ ...prev, [modelId]: true }))
    try {
      await setModelParallel(serverId, modelId, val)
    } finally {
      setSavingSlots((prev) => ({ ...prev, [modelId]: false }))
    }
  }

  const nodeList = Object.values(status.nodes)
  const activeOnNode = (nodeName: string) =>
    status.models.filter((m) => (m.state === 'ready' || m.state === 'loading') && m.nodes.includes(nodeName))

  const handleLoad = async (modelId: string, nodes?: string[]) => {
    const res = await loadModel(serverId, modelId, nodes)
    if (res.ok) void useChatModels.getState().load(true)
  }

  const handleUnload = async (modelId: string) => {
    const res = await unloadModel(serverId, modelId)
    if (res.ok) void useChatModels.getState().load(true)
  }

  return (
    <div data-testid={`router-panel-${serverId}`} className={compact ? 'space-y-2.5 text-xs' : 'space-y-3 text-xs'}>
      <div className="flex items-center justify-between gap-2">
        <span className="eyebrow">
          {serverName ? `${serverName} · Router nodes` : 'Router nodes'}
        </span>
        <button
          type="button"
          disabled={loading}
          onClick={() => void fetchStatus(serverId, true)}
          className="g-press text-[11px] text-[var(--muted)] hover:text-[var(--accent)] disabled:opacity-50"
        >
          {loading ? 'Refreshing…' : 'Refresh'}
        </button>
      </div>

      {error && (
        <div role="alert" className="border border-[var(--danger)] bg-[var(--panel)] px-2 py-1.5 text-[11px] text-[var(--danger)]">
          {error}
        </div>
      )}

      {nodeList.length > 0 && (
        <div data-testid="router-nodes" className="grid grid-cols-1 sm:grid-cols-2 gap-2">
          {nodeList.map((node) => {
            const cap = node.capacity_gb || 0
            const held = node.held_gb || 0
            const pct = cap > 0 ? Math.min(100, Math.round((held / cap) * 100)) : 0
            const runningHere = activeOnNode(node.name)
            return (
              <div
                key={node.name}
                data-testid={`router-node-${node.name}`}
                className="border border-[var(--border)] bg-[var(--bg)] p-2 space-y-1.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium text-[var(--text)]">{node.name}</span>
                  <span className="sys text-[11px] text-[var(--muted)]">
                    {fmtGb(held)} / {fmtGb(cap)}
                  </span>
                </div>
                <div className="h-1.5 w-full bg-[var(--border)] overflow-hidden" aria-hidden="true">
                  <div
                    className={`h-full ${pct > 90 ? 'bg-[var(--warn)]' : 'bg-[var(--accent)]'}`}
                    style={{ width: `${pct}%` }}
                  />
                </div>
                <div className="flex items-center justify-between gap-1 text-[10px] text-[var(--faint)]">
                  <span>
                    {node.mem_available_gb != null ? `${fmtGb(node.mem_available_gb)} free` : `${fmtGb(Math.max(0, cap - held))} free`}
                  </span>
                  <span>
                    {runningHere.length === 0 ? 'idle' : `${runningHere.length} active`}
                  </span>
                </div>
                {runningHere.length > 0 && (
                  <div className="flex flex-wrap gap-1 pt-0.5">
                    {runningHere.map((m) => {
                      const effSlots = lookupModelParallel(server, m.id) ?? defaultParallel
                      const mLoad = liveByModel[m.id.toLowerCase()]
                      const mSp = fmtTokS(lookupModelSpeed(serverSpeed?.models, m.id))
                      return (
                        <span
                          key={m.id}
                          className="inline-flex items-center gap-1 border border-[var(--border-soft)] px-1.5 py-0.5 text-[10px] text-[var(--text)] max-w-full"
                        >
                          <span className={`inline-block h-2 w-2 shrink-0 rounded-full ${STATE_DOT[m.state] ?? 'bg-[var(--faint)]'}`} />
                          <span className="truncate">{m.id}</span>
                          <span className="sys shrink-0 text-[var(--faint)]">
                            {mLoad?.running ?? 0}/{effSlots}
                          </span>
                          {mSp && (
                            <span className="sys shrink-0 text-[var(--muted)]">{mSp}</span>
                          )}
                        </span>
                      )
                    })}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}

      {status.models.length > 0 && (
        <div data-testid="router-models" className="space-y-1.5">
          <div className="text-[10px] uppercase tracking-wide text-[var(--faint)]">Models &amp; placement</div>
          {status.models.map((m) => {
            const busyState = busy[`${serverId}::${m.id}`]
            const isLoaded = m.state === 'ready' || m.state === 'loading'
            const placements = m.placements && m.placements.length > 0
              ? m.placements
              : (m.nodes.length > 0 ? [{ nodes: m.nodes, mem_gb: m.mem_gb }] : [])

            return (
              <div
                key={m.id}
                data-testid={`router-model-${m.id}`}
                className="flex flex-wrap items-center justify-between gap-2 border border-[var(--border)] bg-[var(--panel)] px-2 py-1.5"
              >
                <div className="flex items-center gap-1.5 min-w-0 flex-1">
                  <span
                    title={m.state}
                    className={`inline-block h-2 w-2 shrink-0 rounded-full ${STATE_DOT[m.state] ?? 'bg-[var(--faint)]'}`}
                  />
                  <span className="truncate text-[var(--text)] font-medium">{m.id}</span>
                  {m.mem_gb != null && (
                    <span className="shrink-0 text-[10px] text-[var(--faint)]">{fmtGb(m.mem_gb)}</span>
                  )}
                  {m.error && (
                    <span className="truncate text-[10px] text-[var(--danger)]" title={m.error}>
                      · {m.error}
                    </span>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-1 shrink-0">
                  <select
                    aria-label={`Parallel slots for ${m.id}`}
                    data-testid={`router-model-slots-${m.id}`}
                    disabled={Boolean(savingSlots[m.id])}
                    title={`Parallel slots for ${m.id} (server default: ${defaultParallel})`}
                    value={(() => {
                      const cur = lookupModelParallel(server, m.id)
                      return cur == null ? '' : String(cur)
                    })()}
                    onChange={(e) => void handleSlotsChange(m.id, e.target.value)}
                    className="border border-[var(--border-soft)] bg-[var(--bg)] px-1 py-0.5 text-[10px] text-[var(--muted)] hover:border-[var(--accent)] hover:text-[var(--text)] disabled:opacity-50"
                  >
                    <option value="">{defaultParallel} slots (default)</option>
                    {(() => {
                      const cur = lookupModelParallel(server, m.id)
                      const opts: number[] = [...SLOT_CHOICES]
                      if (cur != null && !opts.includes(cur)) opts.push(cur)
                      opts.sort((a, b) => a - b)
                      return opts.map((n) => (
                        <option key={n} value={String(n)}>{n} {n === 1 ? 'slot' : 'slots'}</option>
                      ))
                    })()}
                  </select>
                  {busyState ? (
                    <span className="text-[10px] text-[var(--warn)]">
                      {busyState === 'loading' ? 'Loading…' : 'Unloading…'}
                    </span>
                  ) : (
                    <>
                      {placements.map((p) => {
                        const label = placementLabel(p.nodes)
                        const activeHere = isModelActiveOn(m, p.nodes)
                        const actionVerb = isLoaded ? 'Move to' : 'Load on'
                        return (
                          <button
                            key={label}
                            type="button"
                            disabled={activeHere}
                            title={activeHere
                              ? `Loaded on ${label}`
                              : `${actionVerb} ${label}${p.mem_gb != null ? ` (${fmtGb(p.mem_gb)})` : ''}`}
                            onClick={() => void handleLoad(m.id, p.nodes)}
                            className={`g-press border px-1.5 py-0.5 text-[10px] ${
                              activeHere
                                ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)] cursor-default'
                                : 'border-[var(--border-soft)] text-[var(--muted)] hover:border-[var(--accent)] hover:text-[var(--text)]'
                            }`}
                          >
                            {placements.length === 1 && !isLoaded ? `Load (${label})` : label}
                          </button>
                        )
                      })}
                      {placements.length === 0 && !isLoaded && (
                        <button
                          type="button"
                          onClick={() => void handleLoad(m.id)}
                          className="g-press border border-[var(--border-soft)] px-1.5 py-0.5 text-[10px] text-[var(--muted)] hover:border-[var(--accent)] hover:text-[var(--text)]"
                        >
                          Load
                        </button>
                      )}
                      {isLoaded && (
                        <button
                          type="button"
                          onClick={() => void handleUnload(m.id)}
                          className="g-press border border-[var(--border-soft)] px-1.5 py-0.5 text-[10px] text-[var(--muted)] hover:border-[var(--danger)] hover:text-[var(--danger)]"
                        >
                          Unload
                        </button>
                      )}
                    </>
                  )}
                </div>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
