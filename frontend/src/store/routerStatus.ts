import { create } from 'zustand'
import { api, type RouterModel, type RouterStatus } from '../lib/api'

type BusyKey = string // `${serverId}::${modelId}`

type RouterStore = {
  byServer: Record<string, RouterStatus>
  loading: Record<string, boolean>
  busy: Record<BusyKey, 'loading' | 'unloading'>
  error: Record<string, string>
  fetch: (serverId: string, force?: boolean) => Promise<RouterStatus | null>
  fetchAll: (serverIds: string[], force?: boolean) => Promise<void>
  loadModel: (serverId: string, modelId: string, nodes?: string[]) => Promise<{ ok: boolean; error?: string }>
  unloadModel: (serverId: string, modelId: string) => Promise<{ ok: boolean; error?: string }>
  clearError: (serverId: string) => void
}

const FRESH_MS = 8_000
const fetchedAt: Record<string, number> = {}
const inflight: Record<string, Promise<RouterStatus | null> | undefined> = {}

/** For tests: forget cache timestamps and in-flight requests. */
export function resetRouterStatusStore() {
  for (const k of Object.keys(fetchedAt)) delete fetchedAt[k]
  for (const k of Object.keys(inflight)) delete inflight[k]
  useRouterStatus.setState({ byServer: {}, loading: {}, busy: {}, error: {} })
}

export const useRouterStatus = create<RouterStore>((set, get) => ({
  byServer: {},
  loading: {},
  busy: {},
  error: {},

  fetch: async (serverId, force = false) => {
    if (!serverId || typeof api.routerStatus !== 'function') return null
    if (!force && inflight[serverId]) return inflight[serverId]!
    const existing = get().byServer[serverId]
    if (!force && existing && Date.now() - (fetchedAt[serverId] ?? 0) < FRESH_MS) {
      return existing
    }
    let req: Promise<RouterStatus | null> | undefined
    req = (async (): Promise<RouterStatus | null> => {
      set((s) => ({ loading: { ...s.loading, [serverId]: true } }))
      try {
        const st = await api.routerStatus(serverId, force)
        if (!st || typeof st !== 'object') return null
        fetchedAt[serverId] = Date.now()
        set((s) => ({
          byServer: { ...s.byServer, [serverId]: st },
          loading: { ...s.loading, [serverId]: false },
        }))
        return st
      } catch {
        set((s) => ({ loading: { ...s.loading, [serverId]: false } }))
        return null
      } finally {
        if (inflight[serverId] === req) delete inflight[serverId]
      }
    })()
    inflight[serverId] = req
    return req
  },

  fetchAll: async (serverIds, force = false) => {
    await Promise.all(serverIds.map((id) => get().fetch(id, force)))
  },

  loadModel: async (serverId, modelId, nodes) => {
    if (typeof api.routerLoad !== 'function') return { ok: false, error: 'Router API unavailable' }
    const key = `${serverId}::${modelId}`
    set((s) => ({
      busy: { ...s.busy, [key]: 'loading' },
      error: { ...s.error, [serverId]: '' },
    }))
    try {
      const res = await api.routerLoad(serverId, modelId, nodes)
      if (!res.ok) {
        set((s) => ({ error: { ...s.error, [serverId]: res.error || 'Failed to load model' } }))
        return { ok: false, error: res.error }
      }
      if (res.router) {
        fetchedAt[serverId] = Date.now()
        set((s) => ({ byServer: { ...s.byServer, [serverId]: res.router! } }))
      } else {
        await get().fetch(serverId, true)
      }
      return { ok: true }
    } finally {
      set((s) => {
        const next = { ...s.busy }
        delete next[key]
        return { busy: next }
      })
    }
  },

  unloadModel: async (serverId, modelId) => {
    if (typeof api.routerUnload !== 'function') return { ok: false, error: 'Router API unavailable' }
    const key = `${serverId}::${modelId}`
    set((s) => ({
      busy: { ...s.busy, [key]: 'unloading' },
      error: { ...s.error, [serverId]: '' },
    }))
    try {
      const res = await api.routerUnload(serverId, modelId)
      if (!res.ok) {
        set((s) => ({ error: { ...s.error, [serverId]: res.error || 'Failed to unload model' } }))
        return { ok: false, error: res.error }
      }
      if (res.router) {
        fetchedAt[serverId] = Date.now()
        set((s) => ({ byServer: { ...s.byServer, [serverId]: res.router! } }))
      } else {
        await get().fetch(serverId, true)
      }
      return { ok: true }
    } finally {
      set((s) => {
        const next = { ...s.busy }
        delete next[key]
        return { busy: next }
      })
    }
  },

  clearError: (serverId) => set((s) => ({ error: { ...s.error, [serverId]: '' } })),
}))

function findRouterModel(status: RouterStatus | undefined, modelId: string): RouterModel | undefined {
  if (!status?.supported || !status.reachable || !modelId) return undefined
  const want = modelId.toLowerCase()
  return status.models.find((m) => m.id.toLowerCase() === want)
}

function placementsOf(m: RouterModel): string[][] {
  if (m.placements && m.placements.length > 0) {
    return m.placements.map((p) => p.nodes).filter((n) => n.length > 0)
  }
  return m.nodes && m.nodes.length > 0 ? [m.nodes] : []
}

function disjoint(a: string[], b: string[]): boolean {
  const setA = new Set(a)
  return b.every((x) => !setA.has(x))
}

/**
 * Whether two different models can run simultaneously on disjoint nodes of a Slipstream router.
 * Returns null when unknown (non-Slipstream server or model not listed).
 */
export function canModelsCoexist(
  status: RouterStatus | undefined,
  modelA: string,
  modelB: string,
): boolean | null {
  if (!status?.supported || !status.reachable || !modelA || !modelB) return null
  if (modelA.toLowerCase() === modelB.toLowerCase()) return false
  const ma = findRouterModel(status, modelA)
  const mb = findRouterModel(status, modelB)
  if (!ma || !mb) return null
  if (
    (ma.state === 'ready' || ma.state === 'loading') &&
    (mb.state === 'ready' || mb.state === 'loading') &&
    ma.nodes.length > 0 &&
    mb.nodes.length > 0 &&
    disjoint(ma.nodes, mb.nodes)
  ) {
    return true
  }
  const pa = placementsOf(ma)
  const pb = placementsOf(mb)
  if (pa.length === 0 || pb.length === 0) return false
  return pa.some((a) => pb.some((b) => disjoint(a, b)))
}
