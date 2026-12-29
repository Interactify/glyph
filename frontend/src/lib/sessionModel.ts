import { create } from 'zustand'
import { api, type ChatModels, type ChatModel, type ChatServer } from './api'
import { confirmAction } from '../store/confirm'
import { useSessions } from '../store/sessions'
import { useToasts } from '../store/toasts'
import { useRouterStatus } from '../store/routerStatus'
import type { PaletteAction } from './commands'

export const WORKER_SAME = 'same'

// One conversation's model: the listing the picker, `/model` and ⌘K all read, and the ONE function
// that changes it, so a stopped model asks the same question and a refusal shows the same toast
// from all three.

type State = {
  listing: ChatModels | null
  /** Sessions whose model changed while a run was going: the change applies from the next message. */
  fromNext: Record<string, true>
  load: (force?: boolean) => Promise<void>
  clearFromNext: (sessionId: string) => void
}

const FRESH_MS = 10_000
let inflight: Promise<void> | null = null
let loadedAt = 0
let seq = 0
/** For tests: forget the freshness stamp and any request in flight. */
export function resetChatModelsLoad() { inflight = null; loadedAt = 0; seq = 0 }

export const useChatModels = create<State>((set, get) => ({
  listing: null,
  fromNext: {},
  load: async (force = false) => {
    // One request for callers at the same moment, none within the freshness window, and only the
    // latest request writes: the picker, ⌘K and /model all ask on mount.
    if (!force && inflight) return inflight
    if (!force && get().listing && Date.now() - loadedAt < FRESH_MS) return
    const mine = ++seq
    inflight = (async () => {
    try {
      const l = await api.chatModels()
      if (mine !== seq) return
      loadedAt = Date.now()
      set({
        listing: {
          servers: Array.isArray(l?.servers) ? l.servers : [],
          follow: { ref: l?.follow?.ref ?? '' },
          follow_worker: { ref: l?.follow_worker?.ref ?? '' },
        },
      })
    } catch {
      // Keep what we had: a stale listing still names the models; the picker says nothing is known.
      if (!get().listing) set({ listing: { servers: [], follow: { ref: '' }, follow_worker: { ref: '' } } })
    } finally { inflight = null }
    })()
    return inflight
  },
  clearFromNext: (id) => set((s) => {
    if (!s.fromNext[id]) return s
    const { [id]: _gone, ...rest } = s.fromNext
    return { fromNext: rest }
  }),
}))

export function findModel(l: ChatModels | null, ref: string): { server: ChatServer; model: ChatModel } | null {
  if (!l || !ref) return null
  for (const server of l.servers) {
    const model = server.models.find((m) => m.ref === ref)
    if (model) return { server, model }
  }
  return null
}

/** The part of a ref after "<server>::" — what the pill shows when the listing does not know it. */
export const modelIdOf = (ref: string): string => ref.split('::').pop() ?? ref

/** Server-advertised `reasoning_efforts` for a model ref (qualified or plain), or [] if none. */
export function effortsForModel(l: ChatModels | null, ref: string | null | undefined): string[] {
  if (!l || !ref) return []
  const hit = findModel(l, ref)
  if (hit?.model.reasoning_efforts?.length) return hit.model.reasoning_efforts
  const plain = modelIdOf(ref).toLowerCase()
  for (const server of l.servers) {
    const model = server.models.find((m) => m.id.toLowerCase() === plain)
    if (model?.reasoning_efforts?.length) return model.reasoning_efforts
  }
  return []
}

/** 850000 → "850k", 262144 → "262k". */
export function compactContext(n: number | null | undefined): string {
  if (!n) return ''
  return n >= 1000 ? `${Math.round(n / 1000)}k` : String(n)
}

/** Models whose id contains the typed name; an exact id wins outright. */
export function matchModels(l: ChatModels | null, name: string): { server: ChatServer; model: ChatModel }[] {
  const q = name.trim().toLowerCase()
  if (!l || !q) return []
  const all = l.servers.flatMap((server) => server.models.map((model) => ({ server, model })))
  const exact = all.filter((x) => x.model.id.toLowerCase() === q || x.model.ref.toLowerCase() === q)
  return exact.length ? exact : all.filter((x) => x.model.id.toLowerCase().includes(q))
}

/**
 * Set the conversation's model ('' = follow Settings). When `targetNodes` is provided, explicitly
 * loads/moves the model onto those Slipstream node(s) first. Otherwise a stopped model asks first,
 * because starting it may stop one other conversations are using. Returns whether the model changed.
 */
export async function chooseModel(sessionId: string, ref: string, targetNodes?: string[]): Promise<boolean> {
  const listing = useChatModels.getState().listing
  const hit = findModel(listing, ref)
  if (targetNodes && targetNodes.length > 0 && hit) {
    const loadRes = await useRouterStatus.getState().loadModel(hit.server.id, hit.model.id, targetNodes)
    if (!loadRes.ok) {
      useToasts.getState().push(loadRes.error || 'Could not load model on selected node.', 'error')
      return false
    }
    void useChatModels.getState().load(true)
  } else if (hit && hit.model.status === 'stopped') {
    const ok = await confirmAction({
      title: 'Start this model?',
      body: `${hit.model.id} is stopped on ${hit.server.name} — starting it takes ~20 s, and may stop another model other conversations are using.`,
      confirmLabel: 'Use it',
    })
    if (!ok) return false
  }
  const res = await api.setSessionModel(sessionId, ref)
  if (!res.ok) {
    useToasts.getState().push(res.error || 'The model could not be changed.', 'error')
    return false
  }
  useSessions.getState().setFlags(sessionId, { model: ref })
  // Read AFTER the PATCH: a run that ended while it was in flight has nothing to wait for.
  if (useSessions.getState().sessions.find((x) => x.id === sessionId)?.status === 'running') useChatModels.setState((s) => ({ fromNext: { ...s.fromNext, [sessionId]: true } }))
  return true
}

/**
 * Set the conversation's worker/sub-agent model ('' = follow Settings, 'same' = match main,
 * or '<server>::<model>'). Supports optional `targetNodes` for Slipstream cold-start / placement.
 */
export async function chooseWorkerModel(sessionId: string, ref: string, targetNodes?: string[]): Promise<boolean> {
  const listing = useChatModels.getState().listing
  const hit = ref && ref !== WORKER_SAME ? findModel(listing, ref) : null
  if (targetNodes && targetNodes.length > 0 && hit) {
    const loadRes = await useRouterStatus.getState().loadModel(hit.server.id, hit.model.id, targetNodes)
    if (!loadRes.ok) {
      useToasts.getState().push(loadRes.error || 'Could not load worker model on selected node.', 'error')
      return false
    }
    void useChatModels.getState().load(true)
  } else if (hit && hit.model.status === 'stopped') {
    const ok = await confirmAction({
      title: 'Start this worker model?',
      body: `${hit.model.id} is stopped on ${hit.server.name} — starting it takes ~20 s, and may stop another model on that node.`,
      confirmLabel: 'Use it',
    })
    if (!ok) return false
  }
  const res = await api.setSessionWorkerModel(sessionId, ref)
  if (!res.ok) {
    useToasts.getState().push(res.error || 'The worker model could not be changed.', 'error')
    return false
  }
  useSessions.getState().setFlags(sessionId, { worker_model: ref })
  if (useSessions.getState().sessions.find((x) => x.id === sessionId)?.status === 'running') {
    useChatModels.setState((s) => ({ fromNext: { ...s.fromNext, [sessionId]: true } }))
  }
  return true
}

/** ⌘K: "Model: …" for the open session — Follow Settings, then every model of every reachable server. */
export function modelPaletteActions(sessionId: string | null, current: string, l: ChatModels | null): PaletteAction[] {
  if (!sessionId) return []
  const out: PaletteAction[] = []
  if (current) {
    out.push({ id: 'model-follow', label: 'Model: follow Settings', group: 'Session', icon: 'settings',
      keywords: ['default', 'llm', 'reset'], shortcut: '/model default',
      run: () => { void chooseModel(sessionId, '') } })
  }
  for (const server of l?.servers ?? []) {
    if (!server.reachable) continue
    for (const m of server.models) {
      if (m.ref === current) continue
      out.push({ id: `model-${m.ref}`, label: `Model: ${m.id}`, group: 'Session', icon: 'settings',
        keywords: ['llm', 'switch', 'use', server.name], shortcut: '/model',
        run: () => { void chooseModel(sessionId, m.ref) } })
    }
  }
  return out
}

/**
 * `/model <name>` / `/model default`: the note to show. A name matching several models lists them and
 * sets nothing — the person says which, rather than the composer guessing.
 */
export async function runModelCommand(sessionId: string, arg: string): Promise<string> {
  const a = arg.trim()
  if (!a) return 'Usage: /model <name> — or /model default to follow Settings'
  if (a.toLowerCase() === 'default') {
    await chooseModel(sessionId, '')
    return ''
  }
  if (!useChatModels.getState().listing) await useChatModels.getState().load()
  const hits = matchModels(useChatModels.getState().listing, a)
  if (hits.length === 0) return `No model matches "${a}"`
  if (hits.length > 1) {
    return `"${a}" matches ${hits.length} models: ${hits.map((h) => `${h.model.id} (${h.server.name})`).join(', ')} — type more of the name`
  }
  // The backend writes the "Model → …" transcript note; a refusal toasts itself.
  await chooseModel(sessionId, hits[0].model.ref)
  return ''
}

/**
 * `/category <name>`: what to set (absent = nothing) and the note. Names match Settings'
 * categories case-insensitively and the canonical name is stored — the backend matches it exactly,
 * so "code" for "Code" would silently route nowhere. A conversation with its own model ignores its
 * category until it follows Settings again, and the note says so.
 */
export function categoryCommand(arg: string, names: string[], ownModel: boolean): { set?: string; note: string } {
  const a = arg.trim()
  if (!a) return { note: names.length ? `Categories: ${names.join(', ')} — /category <name>` : 'No model categories yet — add them in Settings' }
  const own = ownModel ? ' (this conversation has its own model; the category applies when it follows Settings)' : ''
  if (['none', 'default'].includes(a.toLowerCase())) return { set: '', note: 'Category cleared' + own }
  const hit = names.find((n) => n.toLowerCase() === a.toLowerCase())
  if (!hit) return { note: `Unknown category "${a}" — Categories: ${names.join(', ') || 'none yet'}` }
  return { set: hit, note: `Model category set to "${hit}"` + own }
}
