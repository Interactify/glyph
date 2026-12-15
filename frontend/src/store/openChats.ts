import { create } from 'zustand'
import { api, type OpenChat } from '../lib/api'
import { useSessions } from './sessions'
import { useToasts } from './toasts'

/** Pinned first, then the most recently touched. Array.sort is stable, so ties keep their order. */
const sorted = (chats: OpenChat[]): OpenChat[] =>
  [...chats].sort((a, b) =>
    (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0)
    || (b.updated_at ?? '').localeCompare(a.updated_at ?? ''))

/** Now, as SQLite's `datetime('now')` writes it (UTC, "YYYY-MM-DD HH:MM:SS"), so a stamp made here
 *  sorts against the server's own. */
const serverNow = (): string => new Date().toISOString().slice(0, 19).replace('T', ' ')

/** What events and actions changed while a load was in flight, so the response can't undo it. */
let pending: { added: Map<string, OpenChat>; removed: Set<string> } | null = null

type OpenChatsState = {
  chats: OpenChat[]
  loaded: boolean
  load: () => Promise<void>
  add: (chat: OpenChat) => void
  remove: (sessionId: string) => void
  dropProject: (projectId: string) => void
  patch: (sessionId: string, fields: Partial<OpenChat>) => void
  markDone: (sessionId: string) => Promise<{ ok: boolean; error?: string }>
  togglePin: (sessionId: string) => Promise<void>
  rename: (sessionId: string, title: string) => Promise<void>
}

/** Every open chat across projects — one list, fed by the server's list and its open_chat_* events. */
export const useOpenChats = create<OpenChatsState>((set, get) => ({
  chats: [],
  loaded: false,

  // The server's order is kept as it came.
  load: async () => {
    const mine = { added: new Map<string, OpenChat>(), removed: new Set<string>() }
    pending = mine
    try {
      const fetched = await api.getOpenChats()
      const chats = fetched.filter((c) => !mine.removed.has(c.id) && !mine.added.has(c.id))
      set({ chats: [...chats, ...mine.added.values()], loaded: true })
    } finally {
      if (pending === mine) pending = null
    }
  },

  add: (chat) => {
    if (pending) { pending.removed.delete(chat.id); pending.added.set(chat.id, chat) }
    set((s) => ({ chats: sorted([chat, ...s.chats.filter((c) => c.id !== chat.id)]) }))
  },

  remove: (sessionId) => {
    if (pending) { pending.added.delete(sessionId); pending.removed.add(sessionId) }
    set((s) => ({ chats: s.chats.filter((c) => c.id !== sessionId) }))
  },

  dropProject: (projectId) => {
    if (pending) {
      for (const c of get().chats) if (c.project_id === projectId) pending.removed.add(c.id)
      for (const [id, c] of pending.added) if (c.project_id === projectId) pending.added.delete(id)
    }
    set((s) => ({ chats: s.chats.filter((c) => c.project_id !== projectId) }))
  },

  // A pin changes the order (pinned first), and so does a status: the server stamps `updated_at` on
  // every status write (db.set_session_status) and orders the list by it, so the row moves here as
  // it would after a reload. Nothing else a patch carries changes the order.
  patch: (sessionId, fields) =>
    set((s) => {
      if (!s.chats.some((c) => c.id === sessionId)) return s
      const stamped = 'status' in fields ? { ...fields, updated_at: serverNow() } : fields
      const chats = s.chats.map((c) => (c.id === sessionId ? { ...c, ...stamped } : c))
      return { chats: 'pinned' in fields || 'status' in fields ? sorted(chats) : chats }
    }),

  markDone: async (sessionId) => {
    let res: { ok: boolean; error?: string }
    try {
      res = await api.setDone(sessionId, true)
    } catch (err) {
      res = { ok: false, error: err instanceof Error ? err.message : 'Could not reach the server' }
    }
    if (res.ok) get().remove(sessionId)
    else useToasts.getState().push(res.error || 'Could not mark it done', 'error')
    return res
  },

  togglePin: async (sessionId) => {
    const chat = get().chats.find((c) => c.id === sessionId)
    if (!chat) return
    const pinned = !chat.pinned
    await api.setPinned(sessionId, pinned)
    set((s) => ({
      chats: sorted(s.chats.map((c) => (c.id === sessionId ? { ...c, pinned: pinned ? 1 : 0 } : c))),
    }))
    // ⌘K reads the pin of the session on screen from useSessions (Pin / Unpin session).
    useSessions.getState().setPinned(sessionId, pinned)
  },

  rename: async (sessionId, title) => {
    await api.renameSession(sessionId, title)
    get().patch(sessionId, { title })
    if (useSessions.getState().sessions.some((x) => x.id === sessionId)) {
      useSessions.getState().setTitle(sessionId, title)
    }
  },
}))
