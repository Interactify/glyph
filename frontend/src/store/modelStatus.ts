import { create } from 'zustand'
import { api, type ModelStatus } from '../lib/api'

type ModelStatusState = {
  status: ModelStatus
  refresh: () => Promise<void>
}

// Optimistic default: don't flash the "model not ready" banner before the first check.
export const useModelStatus = create<ModelStatusState>((set) => ({
  status: { ready: true, reason: 'ok', base_url: '', model: '' },

  refresh: async () => {
    try {
      set({ status: await api.modelStatus() })
    } catch {
      // Backend unreachable — the "no connection" banner covers that case.
    }
  },
}))
