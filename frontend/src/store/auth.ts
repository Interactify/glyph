import { create } from 'zustand'
import { apiBase } from '../lib/origin'

const API = apiBase(import.meta.env.VITE_API_URL)

type AuthState = {
  needsLogin: boolean
  requireLogin: () => void
  checkStatus: () => Promise<void>
  login: (username: string, password: string) => Promise<boolean>
  logout: () => Promise<void>
}

export const useAuth = create<AuthState>((set) => ({
  needsLogin: false,

  requireLogin: () => set({ needsLogin: true }),

  checkStatus: async () => {
    try {
      const res = await fetch(`${API}/api/auth/status`, { credentials: 'include' })
      if (!res.ok) {
        if (res.status === 401) set({ needsLogin: true })
        return
      }
      const data: { network_access: boolean; has_credentials: boolean; authed: boolean } = await res.json()
      if (!data.authed) set({ needsLogin: true })
    } catch {
      // network error — don't gate the UI; backend may be starting up
    }
  },

  login: async (username: string, password: string) => {
    try {
      const res = await fetch(`${API}/api/login`, {
        method: 'POST',
        credentials: 'include',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ username, password }),
      })
      if (res.ok) {
        set({ needsLogin: false })
        return true
      }
      return false
    } catch {
      return false
    }
  },

  logout: async () => {
    try {
      const { api } = await import('../lib/api')
      await api.logoutApi()
    } catch {
      // ignore network errors — still show login page
    }
    set({ needsLogin: true })
  },
}))
