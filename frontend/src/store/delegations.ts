import { create } from 'zustand'
import { api, type Delegation } from '../lib/api'

type State = {
  bySession: Record<string, Delegation[]>
  openEvents: Record<string, Array<Record<string, unknown>>>
  // Which reads have failed. A row that cannot tell "nothing to show" from "I could not look"
  // prints the first as a statement about the user's work when the truth is the second.
  openError: Record<string, string>
  load: (sessionId: string) => Promise<void>
  open: (delegationId: string) => Promise<void>
}

export const useDelegations = create<State>((set) => ({
  bySession: {},
  openEvents: {},
  openError: {},
  load: async (sessionId) => {
    const rows = await api.listDelegations(sessionId)
    set((s) => ({ bySession: { ...s.bySession, [sessionId]: rows } }))
  },
  open: async (delegationId) => {
    try {
      const evs = await api.delegationEvents(delegationId)
      set((s) => ({
        openEvents: { ...s.openEvents, [delegationId]: evs },
        openError: { ...s.openError, [delegationId]: '' },
      }))
    } catch (e) {
      // Swallowed before, which is how a dropped connection became "Nothing was recorded".
      set((s) => ({ openError: { ...s.openError, [delegationId]: String((e as Error)?.message || e) } }))
    }
  },
}))
