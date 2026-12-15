import { create } from 'zustand'
import { api } from '../lib/api'

type GlobalStats = {
  tokensIn: number
  tokensOut: number
  load: () => Promise<void>
  set: (tokensIn: number, tokensOut: number) => void
  add: (prompt: number, completion: number) => void
}

// All-time, persisted token totals (across every session ever) → the "saved" meter.
export const useGlobalStats = create<GlobalStats>((set) => ({
  tokensIn: 0,
  tokensOut: 0,
  load: async () => {
    const d = await api.getGlobalSaved()
    set({ tokensIn: d.tokens_in, tokensOut: d.tokens_out })
  },
  set: (tokensIn, tokensOut) => set({ tokensIn, tokensOut }),  // authoritative (from the backend)
  add: (prompt, completion) =>                                  // live optimistic increment per turn
    set((s) => ({ tokensIn: s.tokensIn + (prompt || 0), tokensOut: s.tokensOut + (completion || 0) })),
}))
