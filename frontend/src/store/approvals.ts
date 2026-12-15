import { create } from 'zustand'
import { api } from '../lib/api'

/** A prompt answered yes/no through /api/approvals/{id}: a risky command (`command`), or — with
 *  `app` — computer use's card asking to see and operate one app (`question`, shown verbatim). */
export type Pending = { id: string; command: string; app?: string; question?: string }

/** The pending card an event (live, or re-read after a refresh) stands for; null for any other. */
export function pendingFromEvent(e: { type: string; id?: string; [k: string]: unknown }): Pending | null {
  if (!e.id) return null
  if (e.type === 'approval_requested') return { id: e.id, command: String(e.command ?? '') }
  if (e.type === 'app_access_requested') {
    return { id: e.id, command: '', app: String(e.app ?? ''), question: String(e.question ?? '') }
  }
  return null
}

type ApprovalsState = {
  pending: Pending[]
  add: (p: Pending) => void
  resolve: (id: string, approved: boolean) => Promise<void>
  /** The asker is gone (`prompt_withdrawn`): the card goes, and nothing is answered. */
  remove: (id: string) => void
  clear: () => void
}

export const useApprovals = create<ApprovalsState>((set, get) => ({
  pending: [],
  add: (p) => set((s) => (s.pending.some((x) => x.id === p.id) ? s : { pending: [...s.pending, p] })),
  resolve: async (id, approved) => {
    set((s) => ({ pending: s.pending.filter((p) => p.id !== id) }))
    await api.resolveApproval(id, approved)
  },
  remove: (id) => set((s) => (s.pending.some((p) => p.id === id)
    ? { pending: s.pending.filter((p) => p.id !== id) } : s)),
  clear: () => set({ pending: [] }),
}))
