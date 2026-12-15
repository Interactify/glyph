import { create } from 'zustand'
import { api, type ProjectVar } from '../lib/api'

type VarsState = {
  projectId: string | null
  vars: ProjectVar[]
  load: (projectId: string) => Promise<void>
  refresh: () => Promise<void>
  add: (key: string, value: string, secret: boolean) => Promise<void>
  remove: (key: string) => Promise<void>
}

export const useVars = create<VarsState>((set, get) => ({
  projectId: null,
  vars: [],

  load: async (projectId) => {
    set({ projectId }) // set first so add/remove work before the fetch resolves
    const vars = await api.getVars(projectId)
    set({ vars })
  },
  refresh: async () => {
    const pid = get().projectId
    if (pid) await get().load(pid)
  },
  add: async (key, value, secret) => {
    const pid = get().projectId
    if (!pid || !key.trim()) return
    await api.setVar(pid, key.trim(), value, secret)
    await get().refresh()
  },
  remove: async (key) => {
    const pid = get().projectId
    if (!pid) return
    await api.deleteVar(pid, key)
    await get().refresh()
  },
}))
