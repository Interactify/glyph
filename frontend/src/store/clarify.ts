import { create } from 'zustand'
import { api } from '../lib/api'

type Pending = { id: string; question: string; options: string[]; multi: boolean; area?: string; intro?: string; can_skip?: boolean; questions?: { question: string; options: string[]; recommended: string; multi?: boolean }[] }

type ClarifyState = {
  pending: Pending[]
  add: (p: { id: string; question: string; options?: string[]; multi?: boolean; area?: string; intro?: string; can_skip?: boolean; questions?: { question: string; options: string[]; recommended: string; multi?: boolean }[] }) => void
  answer: (id: string, text: string) => Promise<void>
  clear: () => void
}

export const useClarify = create<ClarifyState>((set) => ({
  pending: [],
  add: (p) => set((s) => ({ pending: [...s.pending, { ...p, options: p.options ?? [], multi: p.multi ?? false, area: p.area, intro: p.intro, can_skip: p.can_skip, questions: p.questions }] })),
  answer: async (id, text) => {
    set((s) => ({ pending: s.pending.filter((p) => p.id !== id) }))
    await api.resolveClarify(id, text)
  },
  clear: () => set({ pending: [] }),
}))
