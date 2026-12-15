import { create } from 'zustand'
import { api } from '../lib/api'

type Pending = { id: string; prompt: string }

// Pending sudo-password requests. The typed password is sent straight to the resolve endpoint
// and is NEVER stored here (only the request id + prompt label live in this store).
type PasswordState = {
  pending: Pending[]
  add: (p: Pending) => void
  remove: (id: string) => void
  submit: (id: string, password: string) => Promise<void>
  clear: () => void
}

export const usePasswords = create<PasswordState>((set) => ({
  pending: [],
  add: (p) => set((s) => ({ pending: [...s.pending, p] })),
  // Withdrawn by the server: the command that asked is gone, so nobody is listening for an answer.
  remove: (id) => set((s) => ({ pending: s.pending.filter((p) => p.id !== id) })),
  submit: async (id, password) => {
    set((s) => ({ pending: s.pending.filter((p) => p.id !== id) }))
    await api.resolvePassword(id, password)
  },
  clear: () => set({ pending: [] }),
}))
