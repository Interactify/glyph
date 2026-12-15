import { create } from 'zustand'

export type ToastType = 'success' | 'error' | 'info' | 'warning'
export type Toast = { id: number; text: string; type: ToastType }

let counter = 0

type ToastsState = {
  toasts: Toast[]
  push: (text: string, type?: ToastType) => void
  dismiss: (id: number) => void
}

export const useToasts = create<ToastsState>((set) => ({
  toasts: [],
  // Errors and warnings STAY until dismissed. Everything else is a confirmation you already
  // expected, so it can fade — but a failure, or a success that still has something the reader
  // must act on (a merge that landed but left a stash nobody named), is the one message the
  // reader has to finish, and 4.5 seconds was not enough: a merge that failed said why and then
  // took the reason with it, leaving "it doesn't work" as the only thing that could be reported
  // back.
  push: (text, type = 'info') => {
    const id = ++counter
    set((s) => ({ toasts: [...s.toasts, { id, text, type }] }))
    if (type !== 'error' && type !== 'warning') {
      setTimeout(() => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })), 4500)
    }
  },
  dismiss: (id) => set((s) => ({ toasts: s.toasts.filter((t) => t.id !== id) })),
}))
