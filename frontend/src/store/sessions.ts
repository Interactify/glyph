import { create } from 'zustand'
import { api, type Session } from '../lib/api'
import { confirmAction } from './confirm'
import { useWaiting } from './needsYou'
// A cycle (openChats imports this store too); both are only read inside actions, never at load.
import { useOpenChats } from './openChats'

type SessionsState = {
  sessions: Session[]
  selectedId: string | null
  load: (projectId: string) => Promise<void>
  create: (projectId: string, title: string, partId?: string | null) => Promise<string>
  select: (id: string) => void
  togglePin: (session: Session) => Promise<void>
  /** The pin as the server now has it, here only (no request): what useOpenChats.togglePin mirrors. */
  setPinned: (sessionId: string, pinned: boolean) => void
  setStatus: (sessionId: string, status: string) => void
  setTitle: (sessionId: string, title: string) => void
  setCategory: (sessionId: string, category: string) => void
  setWorkingDir: (sessionId: string, working_dir: string) => Promise<void>
  rename: (sessionId: string, title: string) => Promise<void>
  remove: (sessionId: string) => Promise<void>
  /** A rename asked for from outside the row (⌘K): the sidebar's row for this id opens its own
   *  inline editor and clears it. Null when nothing is asked. */
  renaming: string | null
  startRename: (sessionId: string) => void
  endRename: () => void
  /** Write the session's own switches into its record — after the server took them. */
  setFlags: (sessionId: string, flags: Partial<Pick<Session, 'auto_approve' | 'plan_mode' | 'model' | 'worker_model' | 'worker_reasoning_effort'>>) => void
}

/** The project the latest `load` was asked for: an older load that lands after it is dropped. */
let latestLoad: string | null = null

/** Invalidate an in-flight project session read when its project is deleted. */
export function invalidateSessionLoad(projectId: string) {
  if (latestLoad === projectId) latestLoad = null
}

export const useSessions = create<SessionsState>((set, get) => ({
  sessions: [],
  selectedId: null,
  renaming: null,

  load: async (projectId) => {
    // selection is decided by the caller (App), not here
    const since = useWaiting.getState().seq
    latestLoad = projectId
    const sessions = await api.getSessions(projectId)
    if (latestLoad !== projectId) return
    set({ sessions })
    // Each listed session's open prompts, as the server counts them — unless an event said
    // otherwise while the list was on its way.
    const w = useWaiting.getState()
    for (const x of sessions) {
      if ((w.at[x.id] ?? 0) <= since && (x.needs_you ?? 0) !== (w.bySession[x.id]?.count ?? 0)) {
        useWaiting.getState().set(x.id, projectId, x.needs_you ?? 0)
      }
    }
  },

  create: async (projectId, title, partId) => {
    const sess = await api.createSession(projectId, title, partId)
    set((s) => ({ sessions: [sess, ...s.sessions], selectedId: sess.id }))
    return sess.id
  },

  select: (id) => set({ selectedId: id }),

  togglePin: async (session) => {
    const pinned = !session.pinned
    await api.setPinned(session.id, pinned)
    get().setPinned(session.id, pinned)
    // The sidebar's row reads the open-chats store; the server sends no pin event to update it.
    useOpenChats.getState().patch(session.id, { pinned: pinned ? 1 : 0 })
  },

  setPinned: (sessionId, pinned) =>
    // pinned bubbles to the top
    set((s) => {
      if (!s.sessions.some((x) => x.id === sessionId)) return s
      const updated = s.sessions.map((x) => (x.id === sessionId ? { ...x, pinned: pinned ? 1 : 0 } : x))
      updated.sort((a, b) => b.pinned - a.pinned)
      return { sessions: updated }
    }),

  setStatus: (sessionId, status) =>
    set((s) => ({
      sessions: s.sessions.map((x) => (x.id === sessionId ? { ...x, status } : x)),
    })),

  setTitle: (sessionId, title) =>
    set((s) => ({
      sessions: s.sessions.map((x) => (x.id === sessionId ? { ...x, title } : x)),
    })),

  setCategory: (sessionId, category) => {
    set((s) => ({
      sessions: s.sessions.map((x) => (x.id === sessionId ? { ...x, category } : x)),
    }))
    // /category and the composer's picker write here; the sidebar's row shows the open chat's.
    useOpenChats.getState().patch(sessionId, { category })
  },

  setWorkingDir: async (sessionId, working_dir) => {
    const resolved = await api.setSessionWorkingDir(sessionId, working_dir)
    set((s) => ({
      sessions: s.sessions.map((x) => (x.id === sessionId ? { ...x, working_dir: resolved } : x)),
    }))
  },

  rename: async (sessionId, title) => {
    await api.renameSession(sessionId, title)
    get().setTitle(sessionId, title)
  },

  remove: async (sessionId) => {
    await api.deleteSession(sessionId)
    set((s) => {
      const sessions = s.sessions.filter((x) => x.id !== sessionId)
      const selectedId = s.selectedId === sessionId ? (sessions[0]?.id ?? null) : s.selectedId
      return { sessions, selectedId }
    })
  },

  startRename: (sessionId) => set({ renaming: sessionId }),
  endRename: () => set({ renaming: null }),

  setFlags: (sessionId, flags) =>
    set((s) => ({
      sessions: s.sessions.map((x) => (x.id === sessionId ? { ...x, ...flags } : x)),
    })),
}))

/** The model a session runs on ('' = follows Settings). */
export function useSessionModel(sessionId: string | null): string {
  return useSessions((s) => s.sessions.find((x) => x.id === sessionId)?.model ?? '')
}

/** The worker/sub-agent model a session runs on ('' = follows Settings, 'same' = matches main). */
export function useSessionWorkerModel(sessionId: string | null): string {
  return useSessions((s) => s.sessions.find((x) => x.id === sessionId)?.worker_model ?? '')
}

/** Optional thinking depth override for delegated workers in this session ('' = inherit Settings/orchestrator). */
export function useSessionWorkerEffort(sessionId: string | null): string {
  return useSessions((s) => s.sessions.find((x) => x.id === sessionId)?.worker_reasoning_effort ?? '')
}

/**
 * A session's own switches — approve all and plan mode — read from its record here, the ONE place
 * they live (final review I2). They used to be mirrored into the composer store by the composer's
 * mount effect, so ⌘K read a copy that went stale the moment the chat pane was not on screen: after
 * a project switch it said "Approve all: turn on" for a session where it was on. One boolean per
 * selector, so nothing re-renders for another session's change.
 */
export function useSessionFlags(sessionId: string | null): { autoApprove: boolean; planMode: boolean } {
  const autoApprove = useSessions((s) => Boolean(s.sessions.find((x) => x.id === sessionId)?.auto_approve))
  const planMode = useSessions((s) => Boolean(s.sessions.find((x) => x.id === sessionId)?.plan_mode))
  return { autoApprove, planMode }
}

/** Delete a session after the one confirmation every route to it asks (the row's menu, ⌘K).
 *  `title` names a session that is not in this list — the sidebar's open chats span every project,
 *  and this list holds only the selected one's. `remove` deletes by id and drops it here if present. */
export async function askDeleteSession(sessionId: string, title?: string): Promise<void> {
  const name = useSessions.getState().sessions.find((x) => x.id === sessionId)?.title ?? title
  if (name === undefined) return
  if (await confirmAction({ title: `Delete "${name}"?`,
    body: 'The session and its history will be permanently removed.', confirmLabel: 'Delete', danger: true })) {
    await useSessions.getState().remove(sessionId)
  }
}

/** Pin or unpin a session by id — the row's menu and ⌘K both go through the store's togglePin. */
export async function togglePinById(sessionId: string): Promise<void> {
  const s = useSessions.getState().sessions.find((x) => x.id === sessionId)
  if (s) await useSessions.getState().togglePin(s)
}
