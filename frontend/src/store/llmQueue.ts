import { create } from 'zustand'
import { api, type LlmCall, type ServerSpeed } from '../lib/api'

// In-flight + queued model calls — mirrors store/queue.ts. The server is the source of truth and
// pushes the full list on every state change (`llm_queue` ws event); load() seeds the initial view.
// Each server's measured writing speed rides on the same push (`speed`, keyed by server id).
type LlmQueueState = {
  calls: LlmCall[]
  speed: Record<string, ServerSpeed>
  load: () => Promise<void>
  /** `speed` absent (a server from before it was sent) keeps the last known one. */
  setCalls: (calls: LlmCall[], speed?: Record<string, ServerSpeed>) => void
}

export const useLlmQueue = create<LlmQueueState>((set) => ({
  calls: [],
  speed: {},
  load: async () => {
    const q = await api.getLlmQueue()
    set(q.speed ? { calls: q.calls, speed: q.speed } : { calls: q.calls })
  },
  setCalls: (calls, speed) => set(speed ? { calls, speed } : { calls }),
}))
