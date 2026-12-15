import { create } from 'zustand'
import { api } from '../lib/api'
import type { ProjectSpecData, ScopeDimension, ScopeLedger } from '../lib/scopeProgress'

type ScopeState = {
  dimensions: ScopeDimension[]
  // A requirements ledger scopes this session instead of the eight dimensions (legacy).
  ledger: ScopeLedger
  // The unified living Project Spec (replaces legacy scope + requirements ledger).
  spec: ProjectSpecData | null
  sessionId: string | null
  drafting: boolean
  load: (sessionId: string) => Promise<void>
  draft: (sessionId: string, description: string) => Promise<{ ok: boolean; drafted: string[]; error?: string }>
  patch: (sessionId: string, dimension: string, value: string, skipped?: boolean) => Promise<void>
}

export const useScope = create<ScopeState>((set, get) => ({
  dimensions: [],
  ledger: { active: false, confirmed: false },
  spec: null,
  sessionId: null,
  drafting: false,
  load: async (sessionId) => {
    const data = await api.getScope(sessionId)
    set({
      dimensions: data.dimensions ?? [],
      ledger: data.ledger ?? { active: false, confirmed: false },
      spec: data.spec ?? null,
      sessionId,
    })
  },
  // One model call fills in everything the description supports; what it cannot support stays
  // missing on purpose, so the review shows you exactly what is still unanswered.
  draft: async (sessionId, description) => {
    set({ drafting: true })
    try {
      const res = await api.draftScope(sessionId, description)
      if (res.dimensions) set({ dimensions: res.dimensions, sessionId })
      return { ok: res.ok, drafted: res.drafted ?? [], error: res.error }
    } finally { set({ drafting: false }) }
  },
  patch: async (sessionId, dimension, value, skipped = false) => {
    const res = await api.patchScope(sessionId, dimension, value, skipped)
    if (res.dimensions) set({ dimensions: res.dimensions, sessionId })
  },
}))
