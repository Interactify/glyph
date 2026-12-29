import { create } from 'zustand'
import { api, type ProcRecord } from '../lib/api'

type ProcessesState = {
  running: ProcRecord[]
  history: ProcRecord[]
  load: () => Promise<void>
  applyEvent: (rec: ProcRecord) => void
}

export const useProcesses = create<ProcessesState>((set) => ({
  running: [],
  history: [],
  load: async () => { const r = await api.getProcesses(); set({ running: r.running, history: r.history }) },
  applyEvent: (rec) =>
    set((s) => {
      const running = s.running.filter((r) => r.id !== rec.id)
      const history = s.history.filter((r) => r.id !== rec.id)
      return rec.status === 'running'
        ? { running: [rec, ...running] }
        : rec.kind === 'container'
          ? { running }
          : { running, history: [rec, ...history] }
    }),
}))
