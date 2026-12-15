import { useRouterStatus } from '../store/routerStatus'
import { useChatModels } from '../lib/sessionModel'
import type { RouterModel } from '../lib/api'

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

  if (!status?.supported) return null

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
                    {runningHere.map((m) => (
                      <span
                        key={m.id}
                        className="inline-flex items-center gap-1 border border-[var(--border-soft)] px-1.5 py-0.5 text-[10px] text-[var(--text)] max-w-full"
                      >
                        <span className={`inline-block h-2 w-2 shrink-0 rounded-full ${STATE_DOT[m.state] ?? 'bg-[var(--faint)]'}`} />
                        <span className="truncate">{m.id}</span>
                      </span>
                    ))}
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
